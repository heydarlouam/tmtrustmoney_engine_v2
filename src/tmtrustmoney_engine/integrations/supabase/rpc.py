"""The single Supabase RPC invocation boundary.

:class:`SupabaseClient` is the only component that knows how to talk to
Supabase. It owns one ``httpx.AsyncClient`` for the process (created on
``start()``, closed on ``stop()``), attaches the service-role credentials, posts
the exact argument mapping of a typed request to
``POST {url}/rest/v1/rpc/{name}`` and translates every outcome into the
taxonomy in :mod:`~tmtrustmoney_engine.integrations.supabase.errors`.

Rules encoded here:

- **No user impersonation.** Requests whose contract requires an authenticated
  user's JWT are refused with :class:`SupabaseBoundaryError`; the service key is
  never used as a substitute for user authentication.
- **Centralised mapping.** The URL, headers, body and name come from
  :mod:`~tmtrustmoney_engine.integrations.supabase.contracts`; no caller builds
  a URL, header or argument dictionary.
- **Decimal safety in both directions.** The request body is produced once by
  :func:`~tmtrustmoney_engine.integrations.supabase.json_codec.encode_json`
  (``numeric`` arguments are decimal strings, ``jsonb`` decimals are JSON
  numbers) and responses are decoded with ``parse_float=Decimal``, so no value
  ever passes through binary floating point.
- **Idempotent retries only.** A call is retried only when the error is
  transient, the request is marked retry-safe, the request object's declared id
  is the same non-nil UUID that is actually serialised as ``p_request_id``, and
  the request body is serialised once and reused byte-for-byte. A success whose
  payload cannot be decoded is never retried.
- **Honest outcomes.** Every raised error carries the number of attempts and
  whether the operation may have committed; an ambiguous outcome is reported for
  reconciliation by request id instead of being replayed with a new one. A
  response that arrives but cannot be decoded (malformed JSON, too deeply
  nested, or an undecodable compressed body) is ambiguous: the server may have
  committed, so it is classified, logged, reported to health and never retried.
- **No secret leakage.** Neither the service key nor request arguments are
  logged or embedded in exceptions.
- **Bounded diagnostics.** Only the first
  :data:`MAX_ERROR_BODY_BYTES` of an error response are used for classification
  and messages. Result bodies are not streamed: a returned event is expected to
  be small, and streaming is deferred until a caller needs it.

Health: the client reports a ``supabase`` check into the health monitor after
each round trip — a pass on a decodable success, a failure (with a secret-free
reason) on any failure, including an undecodable success — and exposes
:meth:`SupabaseClient.check_health` for an explicit probe. That check proves
connectivity and authentication only; it does not prove event-processing
readiness. Startup itself performs no network I/O, so a process with wrong
credentials still boots and reports the failure through the first call.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final, cast
from uuid import UUID

import httpx

from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.health.monitor import HealthMonitor
from tmtrustmoney_engine.integrations.supabase.contracts import (
    TABLE_PROJECTIONS,
    ReadableTable,
    RpcAuthContext,
    RpcName,
    RpcRequest,
    TableProjection,
    contract_for,
    durable_request_id,
    request_identifier,
)
from tmtrustmoney_engine.integrations.supabase.errors import (
    SupabaseBoundaryError,
    SupabaseError,
    SupabaseNetworkError,
    SupabaseProtocolError,
    SupabaseTimeoutError,
    classify_http_error,
)
from tmtrustmoney_engine.integrations.supabase.json_codec import (
    JsonCodecError,
    JsonValue,
    decode_json,
    encode_json,
)

logger = logging.getLogger(__name__)

SUPABASE_HEALTH_CHECK: Final[str] = "supabase"
DEFAULT_RPC_TIMEOUT_SECONDS: Final[float] = 10.0
DEFAULT_HEALTH_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_MAX_ATTEMPTS: Final[int] = 3
DEFAULT_BACKOFF_SECONDS: Final[float] = 0.2

#: Only this many bytes of an error response are parsed or reported.
MAX_ERROR_BODY_BYTES: Final[int] = 8 * 1024
#: Upper bound applied to a server-provided ``Retry-After`` hint.
MAX_RETRY_AFTER_SECONDS: Final[float] = 30.0

#: Default page size for a typed table read (rows per ``Range`` request).
READ_DEFAULT_PAGE_SIZE: Final[int] = 500
#: A single read request never asks for more rows than this.
READ_MAX_PAGE_SIZE: Final[int] = 1000
#: Absolute bound on the total rows one table read may accumulate. A read that
#: would exceed it is aborted as a protocol failure instead of unboundedly
#: buffering the table.
READ_ABSOLUTE_MAX_ROWS: Final[int] = 10_000

_REST_PREFIX: Final[str] = "/rest/v1"
_HEALTH_OPERATION: Final[str] = "health_check"

# Transport failures that prove the request was never written to a connection,
# so nothing can have committed.
_NOT_SENT_ERRORS: Final[tuple[type[BaseException], ...]] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry policy for transient failures of retry-safe requests."""

    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if not math.isfinite(self.backoff_seconds) or self.backoff_seconds < 0:
            raise ValueError("backoff_seconds must be a finite, non-negative number")

    def delay_before(self, next_attempt: int) -> float:
        """Exponential backoff before ``next_attempt`` (1-based)."""
        return self.backoff_seconds * float(2 ** max(0, next_attempt - 2))


@dataclass(frozen=True, slots=True)
class RpcResult:
    """A successful RPC response, kept close to the database's own shape."""

    rpc: RpcName
    payload: JsonValue
    attempts: int
    request_id: UUID | None = None

    def rows(self) -> tuple[Mapping[str, JsonValue], ...]:
        """Return the response as rows.

        A single composite result becomes one row; a set-returning RPC becomes
        one row per array element.

        Raises:
            SupabaseProtocolError: if the payload is neither an object nor an
                array of objects. The HTTP call succeeded, so the error reports
                the operation as possibly committed.
        """
        payload = self.payload
        if isinstance(payload, Mapping):
            return (cast(Mapping[str, JsonValue], payload),)
        if isinstance(payload, list):
            rows: list[Mapping[str, JsonValue]] = []
            for item in payload:
                if not isinstance(item, Mapping):
                    raise self._shape_error("RPC returned a non-object row")
                rows.append(cast(Mapping[str, JsonValue], item))
            return tuple(rows)
        raise self._shape_error("RPC returned an unexpected payload shape")

    def first_row(self) -> Mapping[str, JsonValue]:
        """Return the first row.

        Raises:
            SupabaseProtocolError: if no row was returned.
        """
        rows = self.rows()
        if not rows:
            raise self._shape_error("RPC returned no rows")
        return rows[0]

    def _shape_error(self, message: str) -> SupabaseProtocolError:
        return SupabaseProtocolError(
            self.rpc.value,
            message,
            attempts=self.attempts,
            possibly_committed=True,
        )


@dataclass(frozen=True, slots=True)
class ReadResult:
    """A successful typed table read, kept close to the database's own shape.

    ``rows`` are raw, decoded PostgREST rows (known column keys only, per the
    contract projection); they are *not* domain objects. The typed conversion
    into :class:`Instrument` / :class:`Account` / :class:`Order` lives in
    :mod:`~tmtrustmoney_engine.integrations.supabase.reads`, one layer up.

    ``total_known`` is the total row count reported via the ``Content-Range``
    header when the server provided one, otherwise ``None``.
    """

    table: ReadableTable
    rows: tuple[Mapping[str, JsonValue], ...]
    attempts: int
    pages: int
    total_known: int | None = None


class SupabaseClient:
    """Lifecycle-managed, typed client for the existing Supabase RPCs."""

    def __init__(
        self,
        *,
        url: str,
        service_key: Secret,
        timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        health_timeout_seconds: float = DEFAULT_HEALTH_TIMEOUT_SECONDS,
        retry: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        monitor: HealthMonitor | None = None,
        check_name: str = SUPABASE_HEALTH_CHECK,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._timeout_seconds = _validated_timeout("timeout_seconds", timeout_seconds)
        self._health_timeout_seconds = _validated_timeout(
            "health_timeout_seconds", health_timeout_seconds
        )
        key = service_key.reveal()
        if not key.strip():
            raise ValueError("service_key must not be blank")
        if "\r" in key or "\n" in key:
            raise ValueError("service_key must not contain line breaks")

        self._rest_base = url.rstrip("/") + _REST_PREFIX
        self._service_key = service_key
        self._retry = retry if retry is not None else RetryPolicy()
        self._transport = transport
        self._monitor = monitor
        self._check_name = check_name
        self._sleep = sleep
        self._http: httpx.AsyncClient | None = None

    @property
    def is_started(self) -> bool:
        """Whether the underlying HTTP client is open."""
        return self._http is not None

    @property
    def monitor(self) -> HealthMonitor | None:
        """The health monitor this client reports into, if any."""
        return self._monitor

    async def start(self) -> None:
        """Create the underlying HTTP client.

        No network I/O happens here: credentials are exercised by the first RPC
        or by :meth:`check_health`, so a wrong key is reported as a classified
        error rather than as an unavailable engine.

        Raises:
            RuntimeError: if the client is already started.
        """
        if self._http is not None:
            raise RuntimeError("Supabase client is already started")

        try:
            self._http = httpx.AsyncClient(
                headers={
                    "apikey": self._service_key.reveal(),
                    "Authorization": f"Bearer {self._service_key.reveal()}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(self._timeout_seconds),
                transport=self._transport,
            )
        except BaseException:
            self._http = None
            raise

        logger.info(
            "supabase client started",
            extra={"timeout_seconds": self._timeout_seconds},
        )

    async def stop(self) -> None:
        """Close the HTTP client and release its connections. Idempotent.

        A failing ``aclose()`` is reported with its type and message before the
        original exception is re-raised, so the cleanup failure stays explainable
        instead of being reduced to a shutdown error. The client is not reopened;
        a second ``stop()`` is a no-op.
        """
        http, self._http = self._http, None
        if http is None:
            return
        try:
            await http.aclose()
        except BaseException as exc:
            logger.error(
                "supabase client close failed",
                extra={"error_type": type(exc).__name__, "error": str(exc)},
            )
            raise
        logger.info("supabase client stopped")

    async def call(self, request: RpcRequest, *, timeout_seconds: float | None = None) -> RpcResult:
        """Invoke one confirmed RPC and return its result.

        Args:
            request: Typed request; its body is serialised once and reused
                unchanged for every attempt.
            timeout_seconds: Per-call timeout, defaulting to the configured one.

        Raises:
            SupabaseBoundaryError: if the RPC requires an authenticated user.
            RuntimeError: if the client has not been started.
            SupabaseError: the classified failure of the call. ``attempts`` and
                ``possibly_committed`` describe what is actually known.
        """
        contract = contract_for(request.rpc)
        if contract.context is not RpcAuthContext.ENGINE:
            raise SupabaseBoundaryError(
                request.rpc.value,
                "requires an authenticated user context; the engine must not "
                "substitute service-role credentials for user authentication",
            )
        if not contract.arguments_documented:
            raise SupabaseProtocolError(
                request.rpc.value, "argument contract is not confirmed in this repository"
            )

        http = self._require_started()
        url = f"{self._rest_base}/rpc/{request.rpc.value}"
        arguments = request.arguments()
        body = encode_json(arguments)
        retry_id = _retry_identifier(request, arguments)
        result_id = durable_request_id(arguments)
        timeout = (
            self._timeout_seconds
            if timeout_seconds is None
            else _validated_timeout("timeout_seconds", timeout_seconds)
        )

        attempt = 0
        while True:
            attempt += 1
            logger.debug(
                "supabase rpc attempt",
                extra={"rpc": request.rpc.value, "attempt": attempt},
            )
            error: SupabaseError
            try:
                response = await http.post(url, content=body, timeout=timeout)
            except httpx.DecodingError as exc:
                # The HTTP exchange completed; only the body is unreadable, so
                # the server may already have committed. Never retried.
                error = _decoding_error(request.rpc, exc, attempt)
            except httpx.TransportError as exc:
                error = _transport_error(request.rpc, exc, attempt)
            else:
                if response.is_success:
                    try:
                        result = self._parse(request, response, attempt, result_id)
                    except SupabaseProtocolError as protocol_error:
                        self._record_failure(protocol_error)
                        _log_failure(protocol_error)
                        raise
                    self._record_healthy()
                    return result
                error = classify_http_error(
                    request.rpc.value,
                    response.status_code,
                    _bounded_body(response),
                    attempts=attempt,
                    retry_after=_retry_after(response),
                )

            if not self._may_retry(error, attempt, request, retry_id):
                self._record_failure(error)
                _log_failure(error)
                raise error

            logger.warning(
                "supabase rpc transient failure; retrying",
                extra={
                    "rpc": request.rpc.value,
                    "attempt": attempt,
                    "error_type": type(error).__name__,
                    "possibly_committed": error.possibly_committed,
                },
            )
            await self._sleep(self._retry_delay(error, attempt))

    async def read_table(
        self,
        table: ReadableTable,
        *,
        page_size: int = READ_DEFAULT_PAGE_SIZE,
        max_rows: int = READ_ABSOLUTE_MAX_ROWS,
    ) -> ReadResult:
        """Read one confirmed table through PostgREST, paged and bounded.

        The read is service-role and read-only: it issues ``GET`` requests to
        ``{url}/rest/v1/{table}?select=...&order=...`` with a ``Range`` header,
        so it never mutates and can never have committed anything. Every failure
        is therefore reported with ``possibly_committed=False``, and a malformed
        success body is a non-retryable :class:`SupabaseProtocolError` (never
        replayed — reads carry no durable request id).

        Pagination is bounded and deterministic:

        - each request asks for at most ``page_size`` rows (never more than
          :data:`READ_MAX_PAGE_SIZE`);
        - the read stops when a page returns fewer rows than requested, or when
          the ``Content-Range`` total (when provided) has been reached;
        - the accumulated rows may never exceed ``max_rows``; a table that
          would require more is aborted as a protocol failure rather than
          buffered unboundedly;
        - a page that returns more rows than requested is a protocol failure
          (the server ignored the ``Range`` bound).

        Reads are single-attempt: unlike retry-safe RPC mutations there is no
        durable id to replay against, so a transient failure aborts the whole
        read and the caller re-issues it (idempotent by nature).

        Args:
            table: The confirmed table to read.
            page_size: Rows per ``Range`` request.
            max_rows: Absolute bound on total rows accumulated.

        Raises:
            RuntimeError: if the client has not been started.
            SupabaseError: the classified failure of the read; always with
                ``possibly_committed=False``.
        """
        projection = TABLE_PROJECTIONS[table]
        page_size = _validated_page_size(page_size)
        max_rows = _validated_max_rows(max_rows, page_size)

        http = self._require_started()
        url = httpx.URL(f"{self._rest_base}/{projection.table.value}").copy_with(
            params={"select": projection.select, "order": projection.order}
        )

        rows: list[Mapping[str, JsonValue]] = []
        pages = 0
        total: int | None = None
        while True:
            pages += 1
            start = len(rows)
            end = start + page_size - 1
            logger.debug(
                "supabase read page",
                extra={
                    "table": projection.table.value,
                    "page": pages,
                    "range": f"{start}-{end}",
                },
            )
            error: SupabaseError
            try:
                response = await http.get(
                    url, headers={"Range": f"{start}-{end}", "Range-Unit": "items"}
                )
            except httpx.DecodingError as exc:
                # A read commits nothing, so an unreadable body is unambiguous.
                error = SupabaseProtocolError(
                    projection.table.value,
                    f"response body could not be decoded ({type(exc).__name__})",
                    attempts=pages,
                    possibly_committed=False,
                )
                error.__cause__ = exc
                self._record_failure(error)
                _log_read_failure(error)
                raise error from exc
            except httpx.TransportError as exc:
                error = _transport_error(
                    projection.table.value, exc, pages, possibly_committed=False
                )
                self._record_failure(error)
                _log_read_failure(error)
                raise error from exc

            if not response.is_success:
                error = classify_http_error(
                    projection.table.value,
                    response.status_code,
                    _bounded_body(response),
                    attempts=pages,
                    retry_after=None,
                )
                error.possibly_committed = False
                self._record_failure(error)
                _log_read_failure(error)
                raise error

            page_rows = self._decode_read_page(projection, response, pages)
            if len(page_rows) > page_size:
                error = SupabaseProtocolError(
                    projection.table.value,
                    "server returned more rows than the requested page size",
                    http_status=response.status_code,
                    attempts=pages,
                    possibly_committed=False,
                )
                self._record_failure(error)
                _log_read_failure(error)
                raise error
            rows.extend(page_rows)
            if len(rows) > max_rows:
                error = SupabaseProtocolError(
                    projection.table.value,
                    f"read exceeded the maximum row bound ({max_rows})",
                    attempts=pages,
                    possibly_committed=False,
                )
                self._record_failure(error)
                _log_read_failure(error)
                raise error
            total = _content_range_total(response)
            if total is not None and len(rows) >= total:
                break
            if len(page_rows) < page_size:
                break

        self._record_healthy()
        logger.debug(
            "supabase read complete",
            extra={
                "table": projection.table.value,
                "pages": pages,
                "rows": len(rows),
                "total_known": total,
            },
        )
        return ReadResult(
            table=projection.table,
            rows=tuple(rows),
            attempts=pages,
            pages=pages,
            total_known=total,
        )

    def _decode_read_page(
        self,
        projection: TableProjection,
        response: httpx.Response,
        attempts: int,
    ) -> list[Mapping[str, JsonValue]]:
        """Decode one successful read page into a list of object rows."""
        payload: JsonValue
        if not response.content:
            payload = None
        else:
            try:
                payload = decode_json(response.text)
            except JsonCodecError as exc:
                error = SupabaseProtocolError(
                    projection.table.value,
                    str(exc),
                    http_status=response.status_code,
                    attempts=attempts,
                    possibly_committed=False,
                )
                raise error from exc
        if payload is None:
            return []
        if not isinstance(payload, list):
            raise SupabaseProtocolError(
                projection.table.value,
                "read returned a non-array payload",
                http_status=response.status_code,
                attempts=attempts,
                possibly_committed=False,
            )
        page_rows: list[Mapping[str, JsonValue]] = []
        for index, item in enumerate(payload):
            if not isinstance(item, Mapping):
                raise SupabaseProtocolError(
                    projection.table.value,
                    f"read returned a non-object row at index {index}",
                    http_status=response.status_code,
                    attempts=attempts,
                    possibly_committed=False,
                )
            page_rows.append(cast(Mapping[str, JsonValue], item))
        return page_rows

    async def check_health(self) -> None:
        """Probe Supabase connectivity and report the result.

        Uses the REST root, which requires the same credentials as the RPC
        endpoints without touching any business data. A probe never commits
        anything, so failures are never reported as possibly committed.

        Raises:
            SupabaseError: the classified probe failure.
            RuntimeError: if the client has not been started.
        """
        http = self._require_started()
        url = f"{self._rest_base}/"
        error: SupabaseError
        try:
            response = await http.get(url, timeout=self._health_timeout_seconds)
        except httpx.DecodingError as exc:
            # A probe commits nothing, so the outcome is unambiguous even though
            # the response body cannot be read.
            error = _decoding_error(_HEALTH_OPERATION, exc, attempt=1)
            error.possibly_committed = False
            self._record_failure(error)
            _log_failure(error)
            raise error from exc
        except httpx.TransportError as exc:
            error = _transport_error(_HEALTH_OPERATION, exc, attempt=1, possibly_committed=False)
            self._record_failure(error)
            raise error from exc

        if not response.is_success:
            error = classify_http_error(
                _HEALTH_OPERATION,
                response.status_code,
                _bounded_body(response),
                attempts=1,
                retry_after=None,
            )
            # A health probe cannot commit financial state, whatever the status.
            error.possibly_committed = False
            self._record_failure(error)
            raise error

        self._record_healthy()

    def _require_started(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("Supabase client is not started")
        return self._http

    def _may_retry(
        self, error: SupabaseError, attempt: int, request: RpcRequest, retry_id: UUID | None
    ) -> bool:
        """Whether this failure may be attempted again.

        Requires a transient classification, an explicitly retry-safe request, a
        durable identifier that was actually serialised as ``p_request_id``, and
        budget remaining. ``retry_id`` is ``None`` unless the request object's
        declared id is the same non-nil UUID that went over the wire, so a
        request can never be retried against an id the server does not see.
        """
        return (
            error.retryable
            and request.retry_safe
            and retry_id is not None
            and attempt < self._retry.max_attempts
        )

    def _retry_delay(self, error: SupabaseError, attempt: int) -> float:
        """Use a validated ``Retry-After`` hint for 429, otherwise back off."""
        if error.retry_after is not None:
            return error.retry_after
        return self._retry.delay_before(attempt + 1)

    def _parse(
        self,
        request: RpcRequest,
        response: httpx.Response,
        attempt: int,
        request_id: UUID | None,
    ) -> RpcResult:
        """Decode a successful response, never retrying an ambiguous one."""
        payload: JsonValue
        if not response.content:
            payload = None
        else:
            try:
                payload = decode_json(response.text)
            except JsonCodecError as exc:
                error = SupabaseProtocolError(
                    request.rpc.value,
                    str(exc),
                    http_status=response.status_code,
                    attempts=attempt,
                    possibly_committed=True,
                )
                raise error from exc

        logger.debug(
            "supabase rpc succeeded",
            extra={
                "rpc": request.rpc.value,
                "attempt": attempt,
                "http_status": response.status_code,
            },
        )
        return RpcResult(
            rpc=request.rpc,
            payload=payload,
            attempts=attempt,
            request_id=request_id,
        )

    def _record_healthy(self) -> None:
        if self._monitor is not None:
            self._monitor.record_check(self._check_name, healthy=True)

    def _record_failure(self, error: SupabaseError) -> None:
        if self._monitor is None:
            return
        self._monitor.record_check(
            self._check_name,
            healthy=False,
            reason=f"{type(error).__name__}: {error.message[:120]}",
        )


def _validated_timeout(name: str, value: float) -> float:
    """Validate a timeout in seconds; zero would disable the timeout in httpx."""
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number of seconds")
    return value


def _retry_identifier(request: RpcRequest, arguments: Mapping[str, JsonValue]) -> UUID | None:
    """Return the id a retry may replay against, or ``None`` if it is unsafe.

    The request object's declared ``request_id`` and the ``p_request_id`` that is
    actually serialised must be the same non-nil UUID. Anything else — a missing
    or nil declared id, a missing, malformed or different wire id — disables the
    retry rather than silently replaying against an id the server never saw.
    """
    declared = request_identifier(request)
    wire = durable_request_id(arguments)
    return wire if declared is not None and declared == wire else None


def _decoding_error(
    operation: str, exc: httpx.DecodingError, attempt: int
) -> SupabaseProtocolError:
    """Classify an unreadable response body as an ambiguous protocol failure."""
    error = SupabaseProtocolError(
        operation,
        f"response body could not be decoded ({type(exc).__name__})",
        attempts=attempt,
        possibly_committed=True,
    )
    error.__cause__ = exc
    return error


def _transport_error(
    operation: str,
    exc: httpx.TransportError,
    attempt: int,
    *,
    possibly_committed: bool | None = None,
) -> SupabaseError:
    """Classify a transport failure and record what is known about the outcome."""
    committed = (
        not isinstance(exc, _NOT_SENT_ERRORS) if possibly_committed is None else possibly_committed
    )
    error: SupabaseError
    if isinstance(exc, httpx.TimeoutException):
        error = SupabaseTimeoutError(
            operation,
            "no response within the request timeout",
            attempts=attempt,
            possibly_committed=committed,
        )
    else:
        error = SupabaseNetworkError(
            operation,
            f"transport error: {type(exc).__name__}",
            attempts=attempt,
            possibly_committed=committed,
        )
    error.__cause__ = exc
    return error


def _bounded_body(response: httpx.Response) -> str:
    """Return at most :data:`MAX_ERROR_BODY_BYTES` of an error response."""
    return response.text[:MAX_ERROR_BODY_BYTES]


def _retry_after(response: httpx.Response) -> float | None:
    """Parse a ``Retry-After`` delay in seconds, ignored when absent or invalid."""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = int(raw.strip())
    except ValueError:
        # The HTTP-date form is intentionally not supported; fall back to backoff.
        return None
    if seconds < 0:
        return None
    return min(float(seconds), MAX_RETRY_AFTER_SECONDS)


def _validated_page_size(value: int) -> int:
    """Validate a read page size against the documented bounds."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("page_size must be an int")
    if value < 1:
        raise ValueError("page_size must be at least 1")
    if value > READ_MAX_PAGE_SIZE:
        raise ValueError(f"page_size must be at most {READ_MAX_PAGE_SIZE}")
    return value


def _validated_max_rows(value: int, page_size: int) -> int:
    """Validate the absolute read row bound.

    ``max_rows`` must be at least ``page_size`` and may never exceed the hard
    absolute cap :data:`READ_ABSOLUTE_MAX_ROWS`.
    """
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("max_rows must be an int")
    if value < page_size:
        raise ValueError("max_rows must be at least page_size")
    if value > READ_ABSOLUTE_MAX_ROWS:
        raise ValueError(f"max_rows must be at most {READ_ABSOLUTE_MAX_ROWS}")
    return value


def _content_range_total(response: httpx.Response) -> int | None:
    """Return the ``Content-Range`` total row count when the server provided it.

    PostgREST answers a ``Range`` request with ``Content-Range: start-end/total``
    (or ``*/total`` when it ignored the range). An absent or malformed header
    yields ``None`` and the caller falls back to short-page detection.
    """
    raw = response.headers.get("Content-Range")
    if raw is None:
        return None
    total_text = raw.rsplit("/", 1)[-1].strip()
    if total_text in ("", "*"):
        return None
    try:
        return int(total_text)
    except ValueError:
        return None


def _log_read_failure(error: SupabaseError) -> None:
    logger.error(
        "supabase read failed",
        extra={
            "table": error.operation,
            "attempts": error.attempts,
            "error_type": type(error).__name__,
            "retryable": error.retryable,
            "possibly_committed": error.possibly_committed,
            "http_status": error.http_status,
            "code": error.code,
        },
    )


def _log_failure(error: SupabaseError) -> None:
    logger.error(
        "supabase rpc failed",
        extra={
            "rpc": error.operation,
            "attempts": error.attempts,
            "error_type": type(error).__name__,
            "retryable": error.retryable,
            "possibly_committed": error.possibly_committed,
            "http_status": error.http_status,
            "code": error.code,
        },
    )
