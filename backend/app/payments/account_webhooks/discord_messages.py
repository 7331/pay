"""Turns an event into the one line Discord shows, in the words of ``/activity``. A note is free
text, so its markdown is escaped and no mention is parsed: an ``@everyone`` in it pings nobody. An invoice line never
has a payer address, an IP, an order id or metadata."""

from datetime import datetime
import re

from pydantic import JsonValue
from pydantic_core import to_json

from app.payments.account_events.models import AccountEventResponse

# The titles of frontend invoice_descriptions.ts accountEventTitles, for the events a webhook sends.
INVOICE_EVENT_TITLES = {
    "invoice.payment_detected": "Payment seen",
    # XMR only.
    "invoice.seen": "Payment seen, waiting for a block",
    "invoice.payment_held": "Payment held up: the nodes disagree. The operator checks it.",
    "invoice.underpaid": "Underpaid",
    "invoice.paid": "Paid",
    "invoice.overpaid": "Overpaid",
    "invoice.expired": "Expired",
    "invoice.cancelled": "Cancelled",
    "invoice.swept": "Sent to your wallet",
    "invoice.sweep_failed": "Sending to your wallet failed",
    "invoice.late_payment": "Late payment",
    "invoice.stray_payment": "Wrong coin received",
    "invoice.refunded": "Refunded",
    "refund.waiting_for_float": "Refund waiting for float",
    "refund.needs_owner": "Refund needs the operator",
    "schedule.invoice_created": "Scheduled invoice made",
}
PAID_INVOICE_STATUSES = {"paid", "overpaid"}


def read_data_text(data: JsonValue, *path: str) -> str:
    """The string at that path of an event's data, else ""."""
    value = data
    for key in path:
        match value:
            case dict():
                value = value.get(key)
            case _:
                return ""
    match value:
        case str():
            return value
        case _:
            return ""


def escape_discord_markdown(
    text: str,
    *,
    # Discord markdown: emphasis, code, strike, spoiler, quote, heading, list, masked link and escape characters.
    discord_markdown_character_pattern: re.Pattern[str] = re.compile(r"([\\*_~`|>#\-\[\]()<:@])"),
) -> str:
    """Plain text as Discord shows it: each markdown character backslash-escaped, line breaks as spaces."""
    return discord_markdown_character_pattern.sub(r"\\\1", " ".join(text.split()))


def escape_discord_operator_alert_text(
    text: str,
    *,
    # An operator alert is our own sentence, not a maker's (ip-api's quoted words lose their brackets and backticks first,
    # api_alert_checks.py): only bold, strike, spoiler and the escape itself are escaped, so its `commands` show
    # as code and a copied alert has no backslashes in its words. An inner ``_`` is safe while the
    # next ``_`` is followed by a letter or digit (``inv_...``, ``PAY_IP_API_KEY``); a name like ``PAY_X_<CHAIN>`` goes in
    # backticks. Mentions are off (``allowed_mentions``).
    discord_operator_alert_character_pattern: re.Pattern[str] = re.compile(r"([\\*~|])"),
) -> str:
    return discord_operator_alert_character_pattern.sub(r"\\\1", " ".join(text.split()))


def format_decimal_for_display(decimal_text: str) -> str:
    """At most 6 decimals, at least 2 (frontend formatDecimalForDisplay's rule), cut, never rounded up."""
    whole_part, _, fraction_part = decimal_text.partition(".")
    fraction_part = fraction_part[:6].rstrip("0").ljust(2, "0")
    return f"{whole_part}.{fraction_part}"


def describe_invoice_amount(event_data: JsonValue) -> str:
    """``5.00 USD (5.00 USDC)``, ``30.00 POL`` for a coin-priced invoice, ``5.00 USD`` before a coin is picked."""
    asset_symbol = read_data_text(event_data, "invoice", "asset", "symbol")
    amount_due = read_data_text(event_data, "invoice", "amount_due")
    crypto_amount = f"{format_decimal_for_display(amount_due)} {asset_symbol}" if amount_due and asset_symbol else ""
    price_amount = read_data_text(event_data, "invoice", "price", "amount")
    price_currency = read_data_text(event_data, "invoice", "price", "currency")
    if price_amount and price_currency and price_currency != asset_symbol:
        price_text = f"{price_amount} {price_currency}"
        return f"{price_text} ({crypto_amount})" if crypto_amount else price_text
    return crypto_amount or "Invoice"


def describe_received_amount(event_data: JsonValue) -> str:
    """``2.00 of 5.00 USDC received`` while money is arriving or short; "" once paid or before any arrived."""
    if read_data_text(event_data, "invoice", "status") in PAID_INVOICE_STATUSES:
        return ""
    amount_received = read_data_text(event_data, "invoice", "amount_received")
    amount_due = read_data_text(event_data, "invoice", "amount_due")
    asset_symbol = read_data_text(event_data, "invoice", "asset", "symbol")
    if not (amount_received and amount_due and asset_symbol) or not amount_received.strip("0."):
        return ""
    return (
        f"{format_decimal_for_display(amount_received)} of {format_decimal_for_display(amount_due)} "
        f"{asset_symbol} received"
    )


def describe_stray_payments(event_data: JsonValue) -> str:
    """``48.2346 POL`` for each coin the invoice did not ask for, no sender."""
    match event_data:
        case {"invoice": {"stray_payments": list() as stray_payments}}:
            return ", ".join(
                f"{format_decimal_for_display(read_data_text(stray_payment, 'amount'))} "
                f"{read_data_text(stray_payment, 'asset_symbol')}"
                for stray_payment in stray_payments
                if read_data_text(stray_payment, "amount") and read_data_text(stray_payment, "asset_symbol")
            )
        case _:
            return ""


def build_discord_invoice_event_content(account_event: AccountEventResponse, *, note_maximum_length: int = 300) -> str:
    title = INVOICE_EVENT_TITLES.get(account_event.type, account_event.type)
    line_parts = [f"**{title}**: {describe_invoice_amount(account_event.data)}"]
    if account_event.type == "invoice.stray_payment":
        line_parts.append(describe_stray_payments(account_event.data))
    line_parts.append(describe_received_amount(account_event.data))
    if len(note := read_data_text(account_event.data, "invoice", "note")) > note_maximum_length:
        note = note[: note_maximum_length - 1] + "…"
    line_parts.append(escape_discord_markdown(note))
    line_parts.append(read_data_text(account_event.data, "invoice", "url"))
    return " · ".join(line_part for line_part in line_parts if line_part)


def describe_operator_alert_reminders(repeat_hours: int) -> str:
    if repeat_hours == 0:
        return "No reminders (Settings, Discord)"
    return f"Reminder every {repeat_hours} h while it lasts (Settings, Discord)"


def describe_operator_alert_open_since(first_seen_at_text: str) -> str:
    """``Open since <t:1760800000:f> (<t:1760800000:R>)``: Discord shows the reader's own time and how long ago."""
    try:
        unix_seconds = int(datetime.fromisoformat(first_seen_at_text).timestamp())
    except ValueError:
        return ""
    return f"Open since <t:{unix_seconds}:f> (<t:{unix_seconds}:R>)"


def build_discord_operator_alert_content(
    account_event: AccountEventResponse,
    *,
    repeat_hours: int,
    activity_url: str,
    operator_alert_message_maximum_length: int = 1500,
) -> str:
    # What an alert about no chain (the host's backup units, ``record-operator-alert``) names instead.
    chain_text = read_data_text(account_event.data, "chain_id") or "host"
    alert_kind_text = read_data_text(account_event.data, "kind").replace("_", " ")
    context_text = ", ".join(escape_discord_operator_alert_text(part) for part in (chain_text, alert_kind_text) if part)
    # Cut once escaped, so the reminder line, the link and a timestamp tag after it always fit in the 2000.
    message_text = escape_discord_operator_alert_text(read_data_text(account_event.data, "message"))
    if len(message_text) > operator_alert_message_maximum_length:
        message_text = message_text[: operator_alert_message_maximum_length - 1]
        # A cut between a backslash and the character it escapes would escape the ellipsis instead.
        if (len(message_text) - len(message_text.rstrip("\\"))) % 2:
            message_text = message_text[:-1]
        message_text += "…"
    match account_event.data:
        case {"is_reminder": True}:
            is_reminder = True
        case _:
            is_reminder = False
    title = "Still needs the operator" if is_reminder else "Needs the operator"
    line_parts = [f"**{title}** ({context_text}): {message_text}"]
    first_seen_at_text = read_data_text(account_event.data, "first_seen_at")
    if is_reminder and first_seen_at_text:
        line_parts.append(describe_operator_alert_open_since(first_seen_at_text))
    line_parts.append(describe_operator_alert_reminders(repeat_hours))
    line_parts.append(activity_url)
    return " · ".join(line_part for line_part in line_parts if line_part)


def build_discord_message_body(content: str) -> str:
    """The Execute Webhook JSON body: the content, sent as Pay, no mentions parsed, no link previews."""
    return to_json(
        {
            "content": content[:2000],
            "username": "Pay",
            "allowed_mentions": {"parse": []},
            # SUPPRESS_EMBEDS.
            "flags": 1 << 2,
        }
    ).decode()


def build_discord_test_message_body() -> str:
    return build_discord_message_body("**Test message** from Pay: news about this account's invoices shows up here.")
