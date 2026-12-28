from app.payments.monero_wallets.models import MoneroWalletValue

# `set subaddress-lookahead 50:1000` (PLAN.md section 14), what a confirmation in the sheet records.
WIDENED_LOOKAHEAD_MINOR_COUNT = 1000
LOOKAHEAD_WARNING_MARGIN_MINOR_COUNT = 50


class MoneroLookaheadService:
    """How close a wallet is to missing a payment. A receiver's wallet scans only so many subaddresses past the last one
    that was paid (200, or what they confirmed), so a long run of unpaid invoices hides the next payment from it
    (https://github.com/monero-project/monero/blob/release-v0.18/src/wallet/wallet2.cpp). We warn 50 before that limit
    and make no more invoices one before it."""

    def count_unreceived_minors(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> int:
        """How many allocated minors lie past ``last_received_minor``: the highest minor of this wallet with an output
        seen in a block (0 when none), not the highest minor of an invoice in status ``paid``."""
        return max(wallet.next_minor_index - 1 - last_received_minor, 0)

    def is_past_warning(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> bool:
        warning_minor_gap = wallet.confirmed_lookahead_minor_count - LOOKAHEAD_WARNING_MARGIN_MINOR_COUNT
        return self.count_unreceived_minors(wallet, last_received_minor=last_received_minor) >= warning_minor_gap

    def is_past_limit(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> bool:
        maximum_minor_gap = wallet.confirmed_lookahead_minor_count - 1
        return self.count_unreceived_minors(wallet, last_received_minor=last_received_minor) >= maximum_minor_gap
