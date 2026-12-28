from eth_utils import to_checksum_address

from app.infrastructure.evm_rpc_api.models import LogEntry
from app.payments.invoices.models import AttributedPayment, AttributedStrayPayment


class TokenTransferAttributionService:
    """Token attribution: which invoice each Transfer log entry paid, and in its own token or another."""

    def select_watched_token_transfer_entries(
        self,
        log_entries_per_chunk: list[list[LogEntry]],
        *,
        invoice_and_own_token_by_deposit: dict[str, tuple[str, str | None]],
        asset_symbol_by_token: dict[str, str],
    ) -> list[tuple[str, int, LogEntry]]:
        """The Transfer log entries of a configured token into a watched deposit with a nonzero amount, each with its
        invoice id and amount, in the order read."""
        transfer_entries: list[tuple[str, int, LogEntry]] = []
        for log_entries in log_entries_per_chunk:
            for entry in log_entries:
                recipient = ("0x" + entry.topics[2][-40:]).lower()
                invoice_and_own_token = invoice_and_own_token_by_deposit.get(recipient)
                amount = int(entry.data, 16) if entry.data not in {"", "0x"} else 0
                if invoice_and_own_token is None or entry.address.lower() not in asset_symbol_by_token or amount == 0:
                    continue
                transfer_entries.append((invoice_and_own_token[0], amount, entry))
        return transfer_entries

    def split_token_transfers_into_payments_and_stray_payments(
        self,
        transfer_entries: list[tuple[str, int, LogEntry]],
        *,
        timestamp_by_block_number: dict[int, int],
        senders_with_code: set[str],
        invoice_and_own_token_by_deposit: dict[str, tuple[str, str | None]],
        asset_symbol_by_token: dict[str, str],
    ) -> tuple[list[AttributedPayment], list[AttributedStrayPayment]]:
        """A transfer in the deposit's own token is a payment, one in any other configured token a stray payment
        (INC-001)."""
        payments: list[AttributedPayment] = []
        stray_payments: list[AttributedStrayPayment] = []
        for invoice_id, amount, entry in transfer_entries:
            sender = to_checksum_address("0x" + entry.topics[1][-40:])
            transfer = AttributedPayment(
                invoice_id=invoice_id,
                transaction_hash=entry.transaction_hash,
                log_index=entry.log_index,
                transaction_index=entry.transaction_index,
                sender=sender,
                sender_has_code=sender in senders_with_code,
                amount_base_units=amount,
                block_number=entry.block_number,
                block_hash=entry.block_hash,
                block_timestamp=timestamp_by_block_number[entry.block_number],
            )
            recipient = ("0x" + entry.topics[2][-40:]).lower()
            if entry.address.lower() == invoice_and_own_token_by_deposit[recipient][1]:
                payments.append(transfer)
            else:
                stray_payments.append(
                    AttributedStrayPayment(
                        asset_symbol=asset_symbol_by_token[entry.address.lower()], **transfer.model_dump()
                    )
                )
        return payments, stray_payments
