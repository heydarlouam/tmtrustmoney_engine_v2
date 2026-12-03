"""Tests for the centralised Supabase RPC contracts.

These tests pin the exact RPC names, authentication contexts, return relations
and ``p_*`` argument mappings. A change here must come from a confirmed
contract, not from a guess.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest

from tmtrustmoney_engine.integrations.supabase.contracts import (
    RPC_CONTRACTS,
    AccountSnapshot,
    AdminEventType,
    CloseReason,
    CompletePendingOrderRequest,
    CreateAdminBalanceAdjustment,
    CreateAdminTransactionDecision,
    CreateCancelOrderRequest,
    CreateCloseOrderRequest,
    CreateDepositRequest,
    CreateEngineCloseOrderEvent,
    CreateOrderRequest,
    CreateWithdrawalRequest,
    EnqueueLiquidation,
    RpcAuthContext,
    RpcName,
    RpcRequest,
    contract_for,
    durable_request_id,
    request_identifier,
    undocumented_rpcs,
)
from tmtrustmoney_engine.integrations.supabase.json_codec import (
    JsonCodecError,
    JsonValue,
    decimal_text,
    encode_json,
    normalize_json_value,
)

REQUEST_ID = UUID("11111111-1111-4111-8111-111111111111")
ORDER_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")
WALLET_ID = UUID("44444444-4444-4444-8444-444444444444")

EXPECTED_NAMES = {
    "create_order_request_v2",
    "create_cancel_order_request_v2",
    "create_close_order_request_v2",
    "create_engine_close_order_event_v2",
    "create_withdrawal_request_v2",
    "create_admin_transaction_decision_v2",
    "create_admin_balance_adjustment_v2",
    "create_deposit_request_v2",
    "enqueue_liquidation_v2",
    "claim_order_events_v2",
    "complete_order_event_v2",
    "complete_pending_order_v2",
    "renew_order_event_lease_v2",
    "fail_order_event_v2",
    "claim_financial_events_v2",
    "complete_financial_event_v2",
    "renew_financial_event_lease_v2",
    "fail_financial_event_v2",
    "claim_liquidation_events_v2",
    "complete_liquidation_event_v2",
    "renew_liquidation_event_lease_v2",
    "fail_liquidation_event_v2",
}


def test_every_rpc_name_matches_the_confirmed_contract() -> None:
    assert {name.value for name in RpcName} == EXPECTED_NAMES


def test_every_rpc_name_is_registered() -> None:
    assert set(RPC_CONTRACTS) == set(RpcName)
    assert {contract.name for contract in RPC_CONTRACTS.values()} == set(RpcName)


def test_registry_is_read_only() -> None:
    with pytest.raises(TypeError):
        RPC_CONTRACTS[RpcName.CREATE_ORDER_REQUEST] = contract_for(  # type: ignore[index]
            RpcName.CREATE_ORDER_REQUEST
        )


@pytest.mark.parametrize(
    "name",
    [
        RpcName.CREATE_ORDER_REQUEST,
        RpcName.CREATE_CANCEL_ORDER_REQUEST,
        RpcName.CREATE_CLOSE_ORDER_REQUEST,
        RpcName.CREATE_WITHDRAWAL_REQUEST,
        RpcName.CREATE_ADMIN_TRANSACTION_DECISION,
        RpcName.CREATE_ADMIN_BALANCE_ADJUSTMENT,
        RpcName.CREATE_DEPOSIT_REQUEST,
    ],
)
def test_user_facing_requests_require_a_user_context(name: RpcName) -> None:
    assert contract_for(name).context is RpcAuthContext.USER


@pytest.mark.parametrize(
    "name",
    [
        RpcName.CREATE_ENGINE_CLOSE_ORDER_EVENT,
        RpcName.ENQUEUE_LIQUIDATION,
        RpcName.CLAIM_ORDER_EVENTS,
        RpcName.COMPLETE_LIQUIDATION_EVENT,
    ],
)
def test_engine_operations_require_the_engine_context(name: RpcName) -> None:
    assert contract_for(name).context is RpcAuthContext.ENGINE


def test_deposit_request_returns_transactions_not_financial_events() -> None:
    assert contract_for(RpcName.CREATE_DEPOSIT_REQUEST).returns == "transactions"
    assert contract_for(RpcName.CREATE_ADMIN_TRANSACTION_DECISION).returns == "financial_events"


def test_all_rpcs_are_documented() -> None:
    assert undocumented_rpcs() == ()
    assert contract_for(RpcName.COMPLETE_PENDING_ORDER).arguments_documented is True


def test_no_request_model_targets_an_undocumented_rpc() -> None:
    modelled = {request.rpc for request in RpcRequest.__subclasses__()}

    assert modelled.isdisjoint(undocumented_rpcs())
    assert modelled == {name for name in RpcName if name not in undocumented_rpcs()}


def test_create_order_request_maps_every_documented_argument() -> None:
    request = CreateOrderRequest(
        request_id=REQUEST_ID,
        symbol="BTCUSDT",
        side="buy",
        order_type="limit",
        size=Decimal("0.25000000"),
        client_request_id="client-1",
        pending_price=Decimal("65000.50"),
        take_profit=Decimal("70000"),
        stop_loss=Decimal("60000"),
    )

    assert request.arguments() == {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_symbol": "BTCUSDT",
        "p_side": "buy",
        "p_order_type": "limit",
        "p_size": "0.25000000",
        "p_client_request_id": "client-1",
        "p_pending_price": "65000.50",
        "p_take_profit": "70000",
        "p_stop_loss": "60000",
    }


def test_create_order_request_serialises_absent_optional_prices_as_null() -> None:
    request = CreateOrderRequest(
        request_id=REQUEST_ID,
        symbol="BTCUSDT",
        side="buy",
        order_type="market",
        size=Decimal("1"),
        client_request_id="client-2",
    )

    arguments = request.arguments()
    assert arguments["p_pending_price"] is None
    assert arguments["p_take_profit"] is None
    assert arguments["p_stop_loss"] is None


def test_cancel_and_close_requests_map_ids_only() -> None:
    cancel = CreateCancelOrderRequest(request_id=REQUEST_ID, order_id=ORDER_ID)
    close = CreateCloseOrderRequest(request_id=REQUEST_ID, order_id=ORDER_ID)
    expected = {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_order_id": "22222222-2222-4222-8222-222222222222",
    }

    assert cancel.arguments() == expected
    assert close.arguments() == expected


def test_engine_close_event_maps_the_allowed_close_reason() -> None:
    request = CreateEngineCloseOrderEvent(
        request_id=REQUEST_ID,
        order_id=ORDER_ID,
        close_reason=CloseReason.TAKE_PROFIT,
    )

    assert request.arguments() == {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_order_id": "22222222-2222-4222-8222-222222222222",
        "p_close_reason": "take_profit",
    }
    assert [reason.value for reason in CloseReason] == ["take_profit", "stop_loss"]
    assert contract_for(request.rpc).context is RpcAuthContext.ENGINE


def test_withdrawal_request_maps_every_documented_argument() -> None:
    request = CreateWithdrawalRequest(
        request_id=REQUEST_ID,
        amount=Decimal("125.00"),
        network="TRC20",
        destination_address="TAddress",
        description="payout",
    )

    assert request.arguments() == {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_amount": "125.00",
        "p_network": "TRC20",
        "p_destination_address": "TAddress",
        "p_description": "payout",
    }


@pytest.mark.parametrize(
    ("member", "expected"),
    [
        (AdminEventType.DEPOSIT_APPROVAL, "deposit_approval"),
        (AdminEventType.DEPOSIT_REJECTION, "deposit_rejection"),
        (AdminEventType.WITHDRAWAL_APPROVAL, "withdrawal_approval"),
        (AdminEventType.WITHDRAWAL_REJECTION, "withdrawal_rejection"),
    ],
)
def test_admin_decision_event_types_are_the_confirmed_values(
    member: AdminEventType, expected: str
) -> None:
    request = CreateAdminTransactionDecision(
        request_id=REQUEST_ID, transaction_id=ORDER_ID, event_type=member
    )

    assert request.arguments()["p_event_type"] == expected


def test_admin_balance_adjustment_maps_every_documented_argument() -> None:
    request = CreateAdminBalanceAdjustment(
        request_id=REQUEST_ID,
        user_id=USER_ID,
        delta=Decimal("-10.5"),
        reason="correction",
    )

    assert request.arguments() == {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_user_id": "33333333-3333-4333-8333-333333333333",
        "p_delta": "-10.5",
        "p_reason": "correction",
    }


def test_deposit_request_maps_every_documented_argument() -> None:
    request = CreateDepositRequest(
        request_id=REQUEST_ID,
        amount=Decimal("500"),
        wallet_id=WALLET_ID,
        transaction_hash="0xabc",
        description="deposit",
    )

    assert request.arguments() == {
        "p_request_id": "11111111-1111-4111-8111-111111111111",
        "p_amount": "500",
        "p_wallet_id": "44444444-4444-4444-8444-444444444444",
        "p_transaction_hash": "0xabc",
        "p_description": "deposit",
    }


def test_enqueue_liquidation_normalises_the_jsonb_payload() -> None:
    request = EnqueueLiquidation(
        request_id=REQUEST_ID,
        account_id=ORDER_ID,
        payload={
            "reason": "maintenance_margin",
            "amount": Decimal("1.50"),
            "wallet": "44444444-4444-4444-8444-444444444444",
            "positions": [{"symbol": "BTCUSDT", "size": Decimal("-0.5")}],
            "partial": False,
            "missing": None,
        },
    )

    # JSONB values keep their JSON types: a Decimal stays numeric (D-020).
    assert request.arguments()["p_payload"] == {
        "reason": "maintenance_margin",
        "amount": Decimal("1.50"),
        "wallet": "44444444-4444-4444-8444-444444444444",
        "positions": [{"symbol": "BTCUSDT", "size": Decimal("-0.5")}],
        "partial": False,
        "missing": None,
    }


def test_arguments_are_deterministic_for_retries() -> None:
    request = EnqueueLiquidation(
        request_id=uuid4(), account_id=ORDER_ID, payload={"a": Decimal("1"), "b": [1, 2]}
    )

    assert request.arguments() == request.arguments()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1"), "1"),
        (Decimal("1.50"), "1.50"),
        (Decimal("1E+2"), "100"),
        (Decimal("-0.00000001"), "-0.00000001"),
        (Decimal("0"), "0"),
    ],
)
def test_decimal_arguments_are_plain_decimal_strings(value: Decimal, expected: str) -> None:
    assert decimal_text(value) == expected


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_non_finite_decimal_arguments_are_rejected(value: Decimal) -> None:
    with pytest.raises(ValueError):
        decimal_text(value)


def test_float_is_rejected_anywhere_in_a_payload() -> None:
    with pytest.raises(JsonCodecError, match="float"):
        normalize_json_value({"amount": 1.5})
    with pytest.raises(JsonCodecError, match="float"):
        normalize_json_value([1.5])


def test_unsupported_payload_values_are_rejected() -> None:
    with pytest.raises(JsonCodecError, match="unsupported"):
        normalize_json_value(object())


def test_jsonb_payload_rejects_non_string_keys_and_uuid_objects() -> None:
    with pytest.raises(JsonCodecError, match="keys must be strings"):
        normalize_json_value({1: "value"})
    with pytest.raises(JsonCodecError, match="unsupported"):
        normalize_json_value({"wallet": WALLET_ID})


def test_requests_carry_their_durable_id_for_idempotency() -> None:
    request = CreateEngineCloseOrderEvent(
        request_id=REQUEST_ID, order_id=ORDER_ID, close_reason=CloseReason.STOP_LOSS
    )

    assert request_identifier(request) == REQUEST_ID
    assert request.retry_safe is True


def test_requests_are_immutable() -> None:
    request = CreateCancelOrderRequest(request_id=REQUEST_ID, order_id=ORDER_ID)

    with pytest.raises(dataclasses.FrozenInstanceError):
        request.order_id = ORDER_ID  # type: ignore[misc]


def test_contract_lookup_rejects_unknown_names() -> None:
    with pytest.raises(KeyError):
        contract_for("not_an_rpc")  # type: ignore[arg-type]


def test_payload_mappings_are_not_mutated_by_arg_building() -> None:
    payload: Mapping[str, object] = {"amount": Decimal("2.00")}
    request = EnqueueLiquidation(request_id=REQUEST_ID, account_id=ORDER_ID, payload=payload)

    assert request.arguments()["p_payload"] == {"amount": Decimal("2.00")}
    assert payload == {"amount": Decimal("2.00")}


# --------------------------------------------------------------------------- #
# The durable id is the one actually serialised as p_request_id
# --------------------------------------------------------------------------- #


def test_durable_request_id_is_read_from_the_wire_arguments() -> None:
    assert durable_request_id({"p_request_id": str(REQUEST_ID)}) == REQUEST_ID


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"p_request_id": REQUEST_ID},  # a UUID is not the encoded form
        {"p_request_id": "not-a-uuid"},
        {"p_request_id": str(UUID(int=0))},
    ],
    ids=["missing", "non-string", "malformed", "nil"],
)
def test_durable_request_id_rejects_anything_but_a_valid_non_nil_wire_id(
    arguments: dict[str, object],
) -> None:
    assert durable_request_id(cast("dict[str, JsonValue]", arguments)) is None


def test_request_identifier_rejects_the_nil_uuid_and_missing_attributes() -> None:
    class _Nil(RpcRequest):
        rpc = RpcName.ENQUEUE_LIQUIDATION
        request_id = UUID(int=0)

        def arguments(self) -> dict[str, JsonValue]:
            return {}

    class _None(RpcRequest):
        rpc = RpcName.ENQUEUE_LIQUIDATION

        def arguments(self) -> dict[str, JsonValue]:
            return {}

    assert request_identifier(_Nil()) is None
    assert request_identifier(_None()) is None


def test_every_engine_mutation_declares_the_id_it_sends() -> None:
    requests: tuple[RpcRequest, ...] = (
        CreateEngineCloseOrderEvent(
            request_id=REQUEST_ID, order_id=ORDER_ID, close_reason=CloseReason.STOP_LOSS
        ),
        EnqueueLiquidation(request_id=REQUEST_ID, account_id=ORDER_ID, payload={}),
    )

    for request in requests:
        assert durable_request_id(request.arguments()) == request_identifier(request) == REQUEST_ID
        assert request.retry_safe is True


EXECUTION_REQUEST_ID = UUID("55555555-5555-4555-8555-555555555555")


def _pending_snapshot() -> AccountSnapshot:
    return AccountSnapshot(
        balance=Decimal("10000.00"),
        equity=Decimal("9500.25"),
        floating_pnl=Decimal("-499.75"),
        used_margin=Decimal("2000.00"),
        free_margin=Decimal("7500.25"),
        pending_margin=Decimal("0.00"),
        margin_level=Decimal("475.0125"),
    )


def test_complete_pending_order_requires_engine_context_and_is_documented() -> None:
    contract = contract_for(RpcName.COMPLETE_PENDING_ORDER)
    assert contract.context is RpcAuthContext.ENGINE
    assert contract.arguments_documented is True


def test_complete_pending_order_request_is_associated_with_its_rpc() -> None:
    request = CompletePendingOrderRequest(
        order_id=ORDER_ID,
        execution_request_id=EXECUTION_REQUEST_ID,
        order_result={},
        account_snapshot=_pending_snapshot(),
    )
    assert request.rpc is RpcName.COMPLETE_PENDING_ORDER


def test_complete_pending_order_request_maps_every_confirmed_argument() -> None:
    request = CompletePendingOrderRequest(
        order_id=ORDER_ID,
        execution_request_id=EXECUTION_REQUEST_ID,
        order_result={"outcome": "filled", "entry_price": Decimal("65000.50")},
        account_snapshot=_pending_snapshot(),
    )

    assert request.arguments() == {
        "p_order_id": str(ORDER_ID),
        "p_execution_request_id": str(EXECUTION_REQUEST_ID),
        "p_order_result": {"outcome": "filled", "entry_price": Decimal("65000.50")},
        "p_account_snapshot": {
            "balance": Decimal("10000.00"),
            "equity": Decimal("9500.25"),
            "floating_pnl": Decimal("-499.75"),
            "used_margin": Decimal("2000.00"),
            "free_margin": Decimal("7500.25"),
            "pending_margin": Decimal("0.00"),
            "margin_level": Decimal("475.0125"),
        },
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("order_id", "not-a-uuid"),
        ("execution_request_id", "not-a-uuid"),
        ("order_id", uuid4().int),
        ("execution_request_id", None),
    ],
)
def test_complete_pending_order_request_rejects_invalid_uuids(field: str, value: object) -> None:
    kwargs: dict[str, object] = {
        "order_id": ORDER_ID,
        "execution_request_id": EXECUTION_REQUEST_ID,
        "order_result": {},
        "account_snapshot": _pending_snapshot(),
    }
    kwargs[field] = value
    with pytest.raises(ValueError):
        CompletePendingOrderRequest(**kwargs)  # type: ignore[arg-type]


def test_complete_pending_order_request_rejects_invalid_json_input() -> None:
    request = CompletePendingOrderRequest(
        order_id=ORDER_ID,
        execution_request_id=EXECUTION_REQUEST_ID,
        order_result={"price": 1.5},
        account_snapshot=_pending_snapshot(),
    )
    with pytest.raises(JsonCodecError):
        request.arguments()


def test_complete_pending_order_request_preserves_decimals_as_json_numbers() -> None:
    request = CompletePendingOrderRequest(
        order_id=ORDER_ID,
        execution_request_id=EXECUTION_REQUEST_ID,
        order_result={"commission": Decimal("0.00000100")},
        account_snapshot=_pending_snapshot(),
    )
    encoded = encode_json(request.arguments()["p_order_result"])
    assert '"0.00000100"' not in encoded
    assert "0.00000100" in encoded


def test_complete_pending_order_request_is_not_generically_retry_safe() -> None:
    request = CompletePendingOrderRequest(
        order_id=ORDER_ID,
        execution_request_id=EXECUTION_REQUEST_ID,
        order_result={},
        account_snapshot=_pending_snapshot(),
    )
    assert request.retry_safe is False
    assert durable_request_id(request.arguments()) is None
    assert request_identifier(request) is None
