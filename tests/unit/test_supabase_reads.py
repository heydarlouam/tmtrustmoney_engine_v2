"""Tests for ``SupabaseClient.read_table`` (Phase 5.5).

Every test uses ``httpx.MockTransport`` so no network, no Supabase project and
no credentials are required. Asserted is the outbound read contract — ``GET``
against the confirmed table URL with the registered ``select``/``order``
projection and the ``Range`` header — plus pagination/completeness rules and
the classified outcome for each response.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest

from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.integrations.supabase.contracts import (
    TABLE_PROJECTIONS,
    ReadableTable,
)
from tmtrustmoney_engine.integrations.supabase.errors import (
    SupabaseNetworkError,
    SupabaseNotFoundError,
    SupabaseProtocolError,
    SupabaseServerError,
)
from tmtrustmoney_engine.integrations.supabase.rpc import (
    READ_ABSOLUTE_MAX_ROWS,
    ReadResult,
    RetryPolicy,
    SupabaseClient,
)

SERVICE_KEY = "service-role-secret-key"
SUPABASE_URL = "https://project.supabase.co"

Handler = Callable[[httpx.Request], httpx.Response]

INSTRUMENTS = ReadableTable.INSTRUMENTS
PROJECTION = TABLE_PROJECTIONS[INSTRUMENTS]


async def _no_sleep(delay: float) -> None:
    """Skip backoff delays in tests."""


def _read_client(handler: Handler) -> SupabaseClient:
    return SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(SERVICE_KEY),
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(backoff_seconds=0.0),
        sleep=_no_sleep,
    )


def _run_read(
    handler: Handler,
    *,
    table: ReadableTable = INSTRUMENTS,
    **kwargs: int,
) -> ReadResult:
    client = _read_client(handler)

    async def scenario() -> ReadResult:
        await client.start()
        try:
            return await client.read_table(table, **kwargs)
        finally:
            await client.stop()

    return asyncio.run(scenario())


class _Recorder:
    """Records the requests a mocked Supabase transport received."""

    def __init__(self, *responses: httpx.Response | BaseException | Handler) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self._responses[min(len(self.requests), len(self._responses)) - 1]
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return response(request)
        return response


def _row(symbol: str = "XAUUSD") -> dict[str, object]:
    return {
        "symbol": symbol,
        "display_name": "Gold",
        "kind": "metal",
        "min_size": 1,
        "max_size": 100,
        "step_size": 1,
        "price_precision": 2,
        "contract_size": 100,
        "enabled": True,
    }


# --------------------------------------------------------------------------- #
# Successful reads: URL, headers, pagination, completeness
# --------------------------------------------------------------------------- #


def test_read_table_issues_get_with_projection_and_range() -> None:
    recorder = _Recorder(httpx.Response(200, json=[_row()], headers={"Content-Range": "0-0/1"}))

    result = _run_read(recorder)

    assert result.table is INSTRUMENTS
    assert result.rows == (_row(),)
    assert result.total_known == 1
    assert result.pages == 1
    assert result.attempts == 1
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.method == "GET"
    assert str(request.url).startswith(f"{SUPABASE_URL}/rest/v1/instruments")
    assert request.url.params["select"] == PROJECTION.select
    assert request.url.params["order"] == PROJECTION.order
    assert request.headers["Range"] == "0-499"
    assert request.headers["Range-Unit"] == "items"
    assert request.headers["apikey"] == SERVICE_KEY
    assert request.headers["authorization"] == f"Bearer {SERVICE_KEY}"


def test_read_table_paginates_until_content_range_total() -> None:
    recorder = _Recorder(
        httpx.Response(
            200,
            json=[_row("XAUUSD"), _row("XAGUSD")],
            headers={"Content-Range": "0-1/3"},
        ),
        httpx.Response(200, json=[_row("BTCUSD")], headers={"Content-Range": "2-2/3"}),
    )

    result = _run_read(recorder, page_size=2)

    assert len(result.rows) == 3
    assert result.pages == 2
    assert result.total_known == 3
    assert [req.headers["Range"] for req in recorder.requests] == ["0-1", "2-3"]


def test_read_table_stops_on_short_page_without_content_range() -> None:
    recorder = _Recorder(
        httpx.Response(200, json=[_row("XAUUSD"), _row("XAGUSD")]),
        httpx.Response(200, json=[_row("BTCUSD")]),
    )

    result = _run_read(recorder, page_size=2)

    assert len(result.rows) == 3
    assert result.pages == 2
    assert result.total_known is None
    assert [req.headers["Range"] for req in recorder.requests] == ["0-1", "2-3"]


def test_read_table_uses_registered_ordering_for_all_tables() -> None:
    for table in ReadableTable:
        recorder = _Recorder(httpx.Response(200, json=[], headers={"Content-Range": "0--1/0"}))
        result = _run_read(recorder, table=table)
        assert result.rows == ()
        assert result.total_known == 0
        request = recorder.requests[0]
        assert request.url.params["select"] == TABLE_PROJECTIONS[table].select
        assert request.url.params["order"] == TABLE_PROJECTIONS[table].order


def test_trading_accounts_projection_aliases_primary_key_and_orders_by_id() -> None:
    projection = TABLE_PROJECTIONS[ReadableTable.TRADING_ACCOUNTS]
    # PostgREST alias: the real `id` PK is returned under `account_id`.
    columns = projection.select.split(",")
    assert "account_id:id" in columns
    assert "id" not in columns
    assert projection.order == "id.asc"
    assert TABLE_PROJECTIONS[ReadableTable.INSTRUMENTS].order == "symbol.asc"
    assert TABLE_PROJECTIONS[ReadableTable.ORDERS].order == "id.asc"


# --------------------------------------------------------------------------- #
# Failure classification (reads never commit -> possibly_committed False)
# --------------------------------------------------------------------------- #


def test_read_table_http_error_is_not_possibly_committed() -> None:
    for status, error_type in (
        (404, SupabaseNotFoundError),
        (500, SupabaseServerError),
    ):
        recorder = _Recorder(httpx.Response(status, text="oops"))
        with pytest.raises(error_type) as excinfo:
            _run_read(recorder)
        assert excinfo.value.possibly_committed is False
        assert excinfo.value.attempts == 1


def test_read_table_transport_error_is_network() -> None:
    recorder = _Recorder(httpx.ConnectError("connection refused"))
    with pytest.raises(SupabaseNetworkError) as excinfo:
        _run_read(recorder)
    assert excinfo.value.possibly_committed is False


def test_read_table_malformed_json_is_protocol_error() -> None:
    recorder = _Recorder(httpx.Response(200, text="not json"))
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder)
    assert excinfo.value.possibly_committed is False


def test_read_table_non_array_payload_is_protocol_error() -> None:
    recorder = _Recorder(httpx.Response(200, json={"symbol": "XAUUSD"}))
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder)
    assert excinfo.value.possibly_committed is False


def test_read_table_overfull_page_is_protocol_error() -> None:
    # Client asks for 1 row; server returns 2.
    recorder = _Recorder(httpx.Response(200, json=[_row("XAUUSD"), _row("XAGUSD")]))
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder, page_size=1)
    assert "more rows" in str(excinfo.value)


def test_read_table_exceeding_max_rows_is_protocol_error() -> None:
    recorder = _Recorder(
        httpx.Response(
            200,
            json=[_row("XAUUSD"), _row("XAGUSD")],
            headers={"Content-Range": "0-1/9"},
        ),
        httpx.Response(
            200,
            json=[_row("BTCUSD"), _row("ETHUSD")],
            headers={"Content-Range": "2-3/9"},
        ),
    )
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder, page_size=2, max_rows=2)
    assert "maximum row bound" in str(excinfo.value)


def test_read_table_empty_payload_is_empty_read() -> None:
    recorder = _Recorder(httpx.Response(200, json=[]))
    result = _run_read(recorder)
    assert result.rows == ()
    assert result.total_known is None
    assert result.pages == 1


def test_read_table_invalid_page_size_is_rejected() -> None:
    recorder = _Recorder(httpx.Response(200, json=[]))
    with pytest.raises(ValueError):
        _run_read(recorder, page_size=0)
    with pytest.raises(ValueError):
        _run_read(recorder, page_size=1001)
    with pytest.raises(TypeError):
        _run_read(recorder, page_size="500")  # type: ignore[arg-type]


def test_read_table_content_range_completion_with_excess_rows_is_protocol_error() -> None:
    # The server reports the total (Content-Range completion) only on the second
    # page, but by then the accumulated rows have exceeded max_rows: the read
    # must abort before accepting the completed total.
    recorder = _Recorder(
        httpx.Response(
            200,
            json=[_row("XAUUSD"), _row("XAGUSD")],
            headers={"Content-Range": "0-1/3"},
        ),
        httpx.Response(200, json=[_row("BTCUSD")], headers={"Content-Range": "2-2/3"}),
    )
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder, page_size=2, max_rows=2)
    assert "maximum row bound" in str(excinfo.value)
    assert excinfo.value.possibly_committed is False


def test_read_table_short_final_page_over_max_rows_is_protocol_error() -> None:
    # No Content-Range totals: the second page is short (which would normally
    # stop the read), but it pushes the accumulated rows over max_rows, which
    # must be detected before the short-page exit.
    recorder = _Recorder(
        httpx.Response(200, json=[_row("XAUUSD"), _row("XAGUSD")]),
        httpx.Response(200, json=[_row("BTCUSD")]),
    )
    with pytest.raises(SupabaseProtocolError) as excinfo:
        _run_read(recorder, page_size=2, max_rows=2)
    assert "maximum row bound" in str(excinfo.value)
    assert excinfo.value.possibly_committed is False


def test_read_table_max_rows_at_absolute_limit_is_accepted() -> None:
    recorder = _Recorder(
        httpx.Response(200, json=[_row()], headers={"Content-Range": "0-0/1"})
    )
    result = _run_read(recorder, max_rows=READ_ABSOLUTE_MAX_ROWS)
    assert len(result.rows) == 1
    assert result.total_known == 1


def test_read_table_max_rows_above_absolute_limit_is_rejected() -> None:
    recorder = _Recorder(httpx.Response(200, json=[]))
    with pytest.raises(ValueError, match="at most"):
        _run_read(recorder, max_rows=READ_ABSOLUTE_MAX_ROWS + 1)


def test_read_table_malformed_content_range_falls_back_to_short_page() -> None:
    recorder = _Recorder(
        httpx.Response(
            200,
            json=[_row("XAUUSD"), _row("XAGUSD")],
            headers={"Content-Range": "0-1/total?"},
        ),
        httpx.Response(200, json=[_row("BTCUSD")]),
    )
    result = _run_read(recorder, page_size=2)
    assert len(result.rows) == 3
    assert result.total_known is None
    assert result.pages == 2
