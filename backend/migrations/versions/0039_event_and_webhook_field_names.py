"""Stored account events and webhook bodies in the API's new names and shapes. Nothing else is renamed: tables, columns
and settings keep their names.

- An event about an invoice holds it under ``invoice`` (it was the whole of ``data``), as ``GET /invoices/{id}`` now
  answers it. A deposit address event says ``deposit_address`` and its type is ``deposit_address.*`` (was
  ``static_address.*``). Any other event's ``chain_key`` is ``chain_id``.
- A webhook delivery sends its stored body on every attempt and again on a resend, so the bodies of finished
  deliveries are rewritten beside the pending ones, a sample's or a test's (``is_test``, was ``test``) included.
  A Discord message is text for people and stays.

Events are snapshots, written by releases of several ages. A field newer than an event is null where the API allows
null. Where it does not: no stray payments and nothing left to pick from (both empty lists), no payment seen, an EVM
network (Monero events have always said their kind), and the network's configured finality time. An amount is never
guessed: a coin-priced invoice asks its ``amount_due``, which taking a partial payment as paid replaced with the sum
received, so there the price is the invoice row's; without one this revision fails and changes nothing.

The conversion is frozen here, on plain JSON, and does not follow the application's models. It refuses an event with a
key it does not know instead of dropping what the key said. Both tables are locked up front, in the order the
application takes them, and a blocked deploy fails within the lock timeout.

Revision ID: 0039
Revises: 0038
"""

from collections.abc import Sequence
from decimal import Decimal
import json

from alembic import op
import sqlalchemy as sa

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

type JsonValue = dict[str, "JsonValue"] | list["JsonValue"] | str | int | float | bool | None
type JSONObject = dict[str, JsonValue]

INVOICE_EVENT_TYPE_PREFIXES = ("invoice.", "refund.", "schedule.")
OLD_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX = "static_address."
NEW_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX = "deposit_address."

EXPECTED_FINALITY_SECONDS_BY_CHAIN = {
    "polygon": 5,
    "polygon_amoy": 5,
    "local_fork": 2,
    "arbitrum": 1020,
    "arbitrum_sepolia": 1260,
    "local_arbitrum_fork": 2,
}


def refuse_unknown_keys(leftover: JSONObject, *, what: str) -> None:
    if leftover:
        raise RuntimeError(f"a stored {what} has keys this revision does not know: {sorted(leftover)}")


def convert_chain(old_chain: JSONObject) -> JSONObject:
    chain = dict(old_chain)
    chain_id = chain.pop("key")
    kind = chain.pop("kind", "evm")
    expected_finality_seconds = chain.pop("expected_finality_seconds", None)
    if expected_finality_seconds is None:
        expected_finality_seconds = EXPECTED_FINALITY_SECONDS_BY_CHAIN[chain_id]
    new_chain = {
        "id": chain_id,
        "name": chain.pop("name"),
        "kind": kind,
        "evm_chain_id": chain.pop("chain_id"),
        "explorer_url": chain.pop("explorer_url"),
        "expected_finality_seconds": expected_finality_seconds,
        "required_confirmations": chain.pop("confirmations_final", None),
    }
    refuse_unknown_keys(chain, what="network")
    return new_chain


def convert_payment_option(old_option: JSONObject) -> JSONObject:
    option = dict(old_option)
    new_option = {
        "chain": convert_chain(option.pop("chain")),
        "asset": option.pop("asset"),
        "amount": option.pop("amount"),
    }
    refuse_unknown_keys(option, what="payment option")
    return new_option


def convert_payment(old_payment: JSONObject) -> JSONObject:
    payment = dict(old_payment)
    new_payment = {
        "transaction_hash": payment.pop("tx_hash"),
        "from_address": payment.pop("sender"),
        "amount": payment.pop("amount"),
        "block_number": payment.pop("block_number"),
        "is_final": payment.pop("final"),
    }
    refuse_unknown_keys(payment, what="payment")
    return new_payment


def convert_stray_payment(old_stray_payment: JSONObject) -> JSONObject:
    stray_payment = dict(old_stray_payment)
    new_stray_payment = {
        "asset_symbol": stray_payment.pop("asset_symbol"),
        "amount": stray_payment.pop("amount"),
        "from_address": stray_payment.pop("sender"),
        "transaction_hash": stray_payment.pop("tx_hash"),
        "block_number": stray_payment.pop("block_number"),
        "is_final": stray_payment.pop("final"),
        "is_swept": stray_payment.pop("swept"),
        "refund_handling": stray_payment.pop("refund_handling"),
    }
    refuse_unknown_keys(stray_payment, what="stray payment")
    return new_stray_payment


def convert_sweep(old_sweep: JSONObject) -> JSONObject:
    sweep = dict(old_sweep)
    new_sweep = {
        "transaction_hash": sweep.pop("tx_hash"),
        "asset_symbol": sweep.pop("asset_symbol", None),
        "amount": sweep.pop("amount"),
        "status": sweep.pop("status"),
    }
    refuse_unknown_keys(sweep, what="sweep")
    return new_sweep


def convert_refund(old_refund: JSONObject) -> JSONObject:
    refund = dict(old_refund)
    new_refund = {
        "transaction_hash": refund.pop("tx_hash"),
        "to_address": refund.pop("recipient"),
        "asset_symbol": refund.pop("asset_symbol"),
        "amount": refund.pop("amount"),
        "status": refund.pop("status"),
    }
    refuse_unknown_keys(refund, what="refund")
    return new_refund


def convert_refund_offer(old_refund_offer: JSONObject) -> JSONObject:
    refund_offer = dict(old_refund_offer)
    new_refund_offer = {
        "is_available": refund_offer.pop("available"),
        "unavailable_reason": refund_offer.pop("reason"),
        "senders": [
            {"from_address": sender["sender"], "amount": sender["amount"]} for sender in refund_offer.pop("senders")
        ],
    }
    refuse_unknown_keys(refund_offer, what="refund offer")
    return new_refund_offer


def format_coin_amount(base_units: int, *, decimals: int) -> str:
    text = format(Decimal(base_units).scaleb(-decimals), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def convert_price(old_invoice: JSONObject, *, coin_priced_invoice: sa.Row | None) -> JSONObject:
    fiat = old_invoice["fiat"]
    if fiat["currency"] is not None:
        return {"amount": fiat["amount"], "currency": fiat["currency"]}
    asset = old_invoice["asset"]
    if asset is None:
        # Its coin was taken out of the configuration before the event: the decimals are unknown, so the amount is too.
        return {"amount": None, "currency": coin_priced_invoice.asset_symbol if coin_priced_invoice else ""}
    if not old_invoice["partial"]:
        return {"amount": old_invoice["amount_due"], "currency": asset["symbol"]}
    if coin_priced_invoice is None:
        raise RuntimeError(f"nothing says what coin-priced invoice {old_invoice['id']} asked")
    return {
        "amount": format_coin_amount(int(coin_priced_invoice.crypto_amount_base_units), decimals=asset["decimals"]),
        "currency": asset["symbol"],
    }


def convert_invoice(old_invoice: JSONObject, *, coin_priced_invoice: sa.Row | None) -> JSONObject:
    """``coin_priced_invoice`` is the row's coin and amount asked, when it was priced in a coin."""
    invoice = dict(old_invoice)
    price = convert_price(old_invoice, coin_priced_invoice=coin_priced_invoice)
    fiat = invoice.pop("fiat")
    chain = convert_chain(invoice.pop("chain"))
    asset = invoice.pop("asset")
    # Monero's counts were at the top level only once something was credited; its own object always had them. Until the
    # payer picks, that object is about the first network offered, which `chain` no longer names either.
    monero = invoice.pop("monero", None)
    counts = monero if monero is not None and asset is not None else {}
    confirmations = invoice.pop("confirmations", None)
    required_confirmations = invoice.pop("confirmations_final", None)
    # No longer sent: the first network's coins (`payment_options` or the pick say them), and two keys of early releases,
    # always empty: an estimate list and an invoice's own webhook address.
    for dropped_key in ("assets", "asset_estimates", "webhook_url"):
        invoice.pop(dropped_key, None)
    new_invoice = {
        "id": invoice.pop("id"),
        "url": invoice.pop("url"),
        "status": invoice.pop("status"),
        "is_partial_payment_accepted": invoice.pop("partial"),
        "has_late_payment": invoice.pop("late_payment"),
        "is_sweep_blocked": invoice.pop("sweep_blocked"),
        "chain": chain if asset is not None else None,
        "asset": asset,
        "payment_options": [convert_payment_option(option) for option in invoice.pop("payment_options", [])],
        "deposit_address": invoice.pop("deposit_address"),
        "amount_due": invoice.pop("amount_due"),
        "amount_received": invoice.pop("amount_received"),
        "amount_remaining": invoice.pop("amount_remaining"),
        "price": price,
        "estimated_value": {"usd": fiat["usd"], "eur": fiat["eur"]},
        "quote": invoice.pop("quote"),
        "note": invoice.pop("note"),
        "return_url": invoice.pop("return_url"),
        "success_url": invoice.pop("success_url", None),
        "expires_at": invoice.pop("expires_at"),
        "underpaid_open_until": invoice.pop("underpaid_open_until"),
        "payment_uri": invoice.pop("payment_uri"),
        "payments": [convert_payment(payment) for payment in invoice.pop("payments")],
        "sweeps": [convert_sweep(sweep) for sweep in invoice.pop("sweeps")],
        "refunds": [convert_refund(refund) for refund in invoice.pop("refunds")],
        "refund_offer": convert_refund_offer(invoice.pop("refund_offer")),
        "stray_payments": [convert_stray_payment(stray_payment) for stray_payment in invoice.pop("stray_payments", [])],
        "is_payment_seen": invoice.pop("seen", False),
        "confirmations": confirmations if confirmations is not None else counts.get("confirmations"),
        "required_confirmations": (
            required_confirmations if required_confirmations is not None else counts.get("confirmations_final")
        ),
        "seller_support_contact": invoice.pop("seller_support_contact", None),
        "created_at": invoice.pop("created_at"),
        "updated_at": invoice.pop("updated_at"),
        "destination_address": invoice.pop("destination_address"),
        "order_id": invoice.pop("order_id"),
        "metadata": invoice.pop("metadata"),
        "underpayment_tolerance_percent": invoice.pop("accuracy_percent"),
        "payment_link_id": invoice.pop("payment_link_id", None),
        "schedule_id": invoice.pop("invoice_schedule_id", None),
        "schedule_period_start": invoice.pop("invoice_schedule_period_start", None),
        "paid_at": invoice.pop("paid_at", None),
        "callback_url": invoice.pop("callback_url", None),
        "replaces_invoice_id": invoice.pop("refreshed_from_invoice_id", None),
        "replaced_by_invoice_id": invoice.pop("refreshed_into_invoice_id", None),
    }
    refuse_unknown_keys(invoice, what="invoice event")
    return new_invoice


def convert_deposit_address_payment(old_payment: JSONObject) -> JSONObject:
    payment = dict(old_payment)
    new_payment = {
        "id": payment.pop("id"),
        "asset_symbol": payment.pop("asset_symbol"),
        "amount": payment.pop("amount"),
        "value_usd": payment.pop("amount_usd"),
        "asset_price_usd": payment.pop("asset_price_usd"),
        "is_credited": payment.pop("credited"),
        "uncredited_reason": payment.pop("uncredited_reason"),
        "transaction_hash": payment.pop("tx_hash"),
        "from_address": payment.pop("sender"),
        "block_number": payment.pop("block_number"),
        "created_at": payment.pop("created_at"),
    }
    refuse_unknown_keys(payment, what="deposit address payment")
    return new_payment


def convert_deposit_address(old_deposit_address: JSONObject) -> JSONObject:
    deposit_address = dict(old_deposit_address)
    new_deposit_address = {
        "id": deposit_address.pop("id"),
        "customer_reference": deposit_address.pop("customer_reference"),
        "chain": convert_chain(deposit_address.pop("chain")),
        "asset_symbols": deposit_address.pop("assets"),
        "address": deposit_address.pop("deposit_address"),
        "destination_address": deposit_address.pop("destination_address"),
        "is_sweep_blocked": deposit_address.pop("sweep_blocked"),
        "total_received_usd": deposit_address.pop("received_usd"),
        "payment_count": deposit_address.pop("payment_count"),
        "last_payment_at": deposit_address.pop("last_payment_at"),
        "created_at": deposit_address.pop("created_at"),
        "payments": [convert_deposit_address_payment(payment) for payment in deposit_address.pop("payments")],
    }
    refuse_unknown_keys(deposit_address, what="deposit address")
    return new_deposit_address


def convert_deposit_address_event(old_data: JSONObject) -> JSONObject:
    data = dict(old_data)
    new_data = {"deposit_address": convert_deposit_address(data.pop("static_deposit_address"))}
    if "payment" in data:
        new_data["payment"] = convert_deposit_address_payment(data.pop("payment"))
    if "sweep" in data:
        sweep = data.pop("sweep")
        new_data["sweep"] = {"transaction_hash": sweep["tx_hash"], "status": sweep["status"]}
    refuse_unknown_keys(data, what="deposit address event")
    return new_data


def convert_event_type(event_type: str) -> str:
    if event_type.startswith(OLD_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX):
        return NEW_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX + event_type.removeprefix(OLD_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX)
    return event_type


def convert_event_data(event_type: str, *, data: JsonValue, coin_priced_invoices: dict[str, sa.Row]) -> JsonValue:
    """``event_type`` is the stored, old one."""
    if event_type.startswith(INVOICE_EVENT_TYPE_PREFIXES):
        return {"invoice": convert_invoice(data, coin_priced_invoice=coin_priced_invoices.get(data["id"]))}
    if event_type.startswith(OLD_DEPOSIT_ADDRESS_EVENT_TYPE_PREFIX):
        return convert_deposit_address_event(data)
    if data is not None and "chain_key" in data:
        return {"chain_id" if key == "chain_key" else key: value for key, value in data.items()}
    return data


def convert_webhook_body(body: str, *, coin_priced_invoices: dict[str, sa.Row]) -> str:
    old_body = json.loads(body)
    new_body = {
        "type": convert_event_type(old_body["type"]),
        "timestamp": old_body["timestamp"],
        "data": convert_event_data(
            old_body["type"],
            data=old_body["data"],
            coin_priced_invoices=coin_priced_invoices,
        ),
    }
    if "test" in old_body:
        new_body["is_test"] = old_body["test"]
    # As the application writes a body: compact, no escapes for non-ASCII text, a fraction as Python writes it.
    return json.dumps(new_body, ensure_ascii=False, separators=(",", ":"))


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE account_events, account_webhook_deliveries IN ACCESS EXCLUSIVE MODE")
    connection = op.get_bind()
    coin_priced_invoices = {
        invoice.id: invoice
        for invoice in connection.execute(
            sa.text(
                "SELECT id, asset_symbol, crypto_amount_base_units FROM invoices"
                " WHERE crypto_amount_base_units IS NOT NULL"
            )
        )
    }
    events = connection.execute(sa.text("SELECT id, event_type, data FROM account_events ORDER BY id")).all()
    if events:
        connection.execute(
            sa.text("UPDATE account_events SET event_type = :event_type, data = CAST(:data AS jsonb) WHERE id = :id"),
            [
                {
                    "id": event.id,
                    "event_type": convert_event_type(event.event_type),
                    "data": json.dumps(
                        convert_event_data(
                            event.event_type,
                            data=event.data,
                            coin_priced_invoices=coin_priced_invoices,
                        )
                    ),
                }
                for event in events
            ],
        )
    deliveries = connection.execute(
        sa.text("SELECT id, receiver_kind, event_type, body FROM account_webhook_deliveries ORDER BY id")
    ).all()
    if deliveries:
        connection.execute(
            sa.text("UPDATE account_webhook_deliveries SET event_type = :event_type, body = :body WHERE id = :id"),
            [
                {
                    "id": delivery.id,
                    "event_type": convert_event_type(delivery.event_type),
                    "body": delivery.body
                    if delivery.receiver_kind == "discord"
                    else convert_webhook_body(delivery.body, coin_priced_invoices=coin_priced_invoices),
                }
                for delivery in deliveries
            ],
        )


def downgrade() -> None:
    raise RuntimeError("forward only: fix forward with a new revision")
