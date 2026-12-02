"""Error taxonomy for the Supabase RPC boundary.

Every failure that crosses the boundary becomes one of these types, so callers
can decide between "retry this" and "this will never succeed" without parsing
HTTP status codes or PostgREST payloads themselves.

Classification:

===========================  =========================================  ==========
Failure                      Type                                       Retryable
===========================  =========================================  ==========
HTTP 401                     :class:`SupabaseAuthenticationError`        no
HTTP 403                     :class:`SupabaseAuthorizationError`         no
HTTP 400 / 409 / 422         :class:`SupabaseValidationError`            no
HTTP 404                     :class:`SupabaseNotFoundError`              no
HTTP 429                     :class:`SupabaseRateLimitError`             yes
HTTP 5xx                     :class:`SupabaseServerError`                yes
connect / read / timeout     :class:`SupabaseNetworkError`,             yes
                             :class:`SupabaseTimeoutError`
malformed success response   :class:`SupabaseProtocolError`              no
user-context RPC attempted   :class:`SupabaseBoundaryError`              no
===========================  =========================================  ==========

A malformed successful response is deliberately **not** retryable: the request
may already have committed, and retrying a mutation whose outcome is unknown is
exactly the mistake D-014 forbids.

**Outcome certainty.** An exception never claims more than the client knows:

- ``attempts`` — how many HTTP attempts were made (``0`` for a failure detected
  before anything was sent, for example a user-context RPC).
- ``possibly_committed`` — ``True`` when the database may have committed the
  operation even though no confirmation was received: a timeout or transport
  error after the request could have been written, a 5xx (which can be generated
  after commit), or a 2xx whose body could not be decoded.
- ``requires_reconciliation`` — shorthand for ``possibly_committed``: the caller
  must resolve the outcome by the durable request id (read the event back),
  never by inventing a new id and retrying as if nothing happened.

Messages are built from the operation name, the HTTP status, the PostgREST error
code and a truncated server message. Authorization headers, the service key and
request arguments are never included, so an exception can be logged or reported
as-is.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, ClassVar, Final

_MAX_MESSAGE_LENGTH: Final[int] = 300

# Status codes that reject the request before any business effect is applied.
# Anything else (a 5xx, an unexpected 3xx or 4xx) is treated conservatively as
# possibly committed.
_REJECTED_STATUSES: Final[frozenset[int]] = frozenset({400, 401, 403, 404, 409, 422, 429})

# Fallbacks for a PostgREST body that the client truncated before it became
# valid JSON: the leading fields are usually intact, so the code survives.
_CODE_PATTERN: Final[re.Pattern[str]] = re.compile(r'"code"\s*:\s*"([^"\\]*)"')
_MESSAGE_PATTERN: Final[re.Pattern[str]] = re.compile(r'"message"\s*:\s*"([^"\\]*)')


class SupabaseError(RuntimeError):
    """Base class for every translated Supabase failure.

    ``retryable`` states whether the operation *may* be attempted again once
    idempotency has been established; ``SupabaseClient`` additionally requires a
    retry-safe request carrying a durable identifier.
    """

    retryable: ClassVar[bool] = False

    def __init__(
        self,
        operation: str,
        message: str,
        *,
        http_status: int | None = None,
        code: str | None = None,
        attempts: int = 0,
        possibly_committed: bool = False,
        retry_after: float | None = None,
    ) -> None:
        self.operation = operation
        self.message = _safe_message(message)
        self.http_status = http_status
        self.code = code
        self.attempts = attempts
        self.possibly_committed = possibly_committed
        self.retry_after = retry_after
        super().__init__(str(self))

    @property
    def requires_reconciliation(self) -> bool:
        """Whether the outcome must be resolved by the durable request id."""
        return self.possibly_committed

    def __str__(self) -> str:
        parts = [f"{self.operation} failed: {self.message}"]
        if self.http_status is not None:
            parts.append(f"(http {self.http_status})")
        if self.code:
            parts.append(f"(code {self.code})")
        if self.attempts:
            parts.append(f"(attempts {self.attempts})")
        if self.possibly_committed:
            parts.append("(possibly committed; reconcile by request id)")
        return " ".join(parts)


class SupabaseAuthenticationError(SupabaseError):
    """The credentials were rejected (missing or invalid key/JWT)."""


class SupabaseAuthorizationError(SupabaseError):
    """The caller is authenticated but not permitted to perform the operation."""


class SupabaseBoundaryError(SupabaseError):
    """The engine tried to invoke an RPC reserved for authenticated users."""


class SupabaseValidationError(SupabaseError):
    """The database rejected the request as invalid, or a business rule refused it."""


class SupabaseNotFoundError(SupabaseError):
    """The RPC or the addressed object does not exist for this project."""


class SupabaseProtocolError(SupabaseError):
    """A successful response could not be interpreted.

    Not retryable: the database may already have committed the operation, so the
    outcome has to be reconciled rather than replayed blindly.
    """


class SupabaseTransientError(SupabaseError):
    """A failure that proves nothing was applied and may succeed on retry."""

    retryable: ClassVar[bool] = True


class SupabaseNetworkError(SupabaseTransientError):
    """The connection failed before a response was received."""


class SupabaseTimeoutError(SupabaseTransientError):
    """No response arrived within the timeout."""


class SupabaseServerError(SupabaseTransientError):
    """The server reported a 5xx failure."""


class SupabaseRateLimitError(SupabaseServerError):
    """The project is rate limited (HTTP 429)."""


def classify_http_error(
    operation: str,
    status_code: int,
    body: str,
    *,
    attempts: int = 0,
    retry_after: float | None = None,
) -> SupabaseError:
    """Translate an error response into the documented exception type.

    ``body`` must already be bounded by the caller: it is used for diagnosis,
    never echoed in full. ``retry_after`` carries a validated ``Retry-After``
    hint (429 only) when one was present.
    """
    code, message = _error_fields(body)
    detail = message or f"HTTP {status_code}"
    possibly_committed = status_code not in _REJECTED_STATUSES

    if status_code == 401:
        return SupabaseAuthenticationError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=possibly_committed,
        )
    if status_code == 403:
        return SupabaseAuthorizationError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=possibly_committed,
        )
    if status_code == 404:
        return SupabaseNotFoundError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=possibly_committed,
        )
    if status_code == 429:
        return SupabaseRateLimitError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=False,
            retry_after=retry_after,
        )
    if status_code >= 500:
        return SupabaseServerError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=possibly_committed,
        )
    if status_code in (400, 409, 422):
        return SupabaseValidationError(
            operation,
            detail,
            http_status=status_code,
            code=code,
            attempts=attempts,
            possibly_committed=possibly_committed,
        )
    return SupabaseError(
        operation,
        detail,
        http_status=status_code,
        code=code,
        attempts=attempts,
        possibly_committed=possibly_committed,
    )


def _error_fields(body: str) -> tuple[str | None, str | None]:
    """Extract the PostgREST ``code`` and ``message`` from an error body."""
    if not body.strip():
        return None, None
    try:
        parsed: Any = json.loads(body)
    except ValueError:
        return _truncated_fields(body)
    if not isinstance(parsed, Mapping):
        return None, None

    code = parsed.get("code")
    message = parsed.get("message")
    return (
        code if isinstance(code, str) and code else None,
        message if isinstance(message, str) and message else None,
    )


def _truncated_fields(body: str) -> tuple[str | None, str | None]:
    """Recover the PostgREST code and message from a body cut off mid-document."""
    code_match = _CODE_PATTERN.search(body)
    message_match = _MESSAGE_PATTERN.search(body)
    return (
        code_match.group(1) if code_match else None,
        message_match.group(1) if message_match else None,
    )


def _safe_message(message: str) -> str:
    """Collapse and bound a diagnostic message.

    Server messages are useful for diagnosis but are not trusted to be short,
    single-line or bounded. Nothing the engine sends (arguments, headers,
    credentials) is ever added to them.
    """
    collapsed = " ".join(message.split())
    if len(collapsed) > _MAX_MESSAGE_LENGTH:
        return collapsed[:_MAX_MESSAGE_LENGTH] + "..."
    return collapsed
