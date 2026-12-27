from app.payments.monero_wallets.models import MoneroWalletValue

# `set subaddress-lookahead 50:1000` (PLAN.md section 14), what a confirmation in the sheet records.
WIDENED_LOOKAHEAD_MINOR_COUNT = 1000
LOOKAHEAD_WARNING_MARGIN_MINOR_COUNT = 50


class MoneroLookaheadService:
    """How close a wallet's run of unreceived subaddress minors is to the end of its receiver's lookahead.

    wallet2 scans minors up to its highest minor with a received output plus its lookahead, less one
    (``expand_subaddresses``: ``minor_end`` is the received-minor label count less one plus
    ``m_subaddress_lookahead_minor``, default ``SUBADDRESS_LOOKAHEAD_MINOR`` 200;
    https://github.com/monero-project/monero/blob/release-v0.18/src/wallet/wallet2.cpp). Confirming a wider lookahead
    does not move that base, it only widens the window past it, so the gap counts from the highest received minor
    and the limits follow the confirmed lookahead: the gate refuses at lookahead minus 1, and warns
    ``LOOKAHEAD_WARNING_MARGIN_MINOR_COUNT`` minors before the confirmed lookahead (150 of 200, 950 of 1000), where
    `/activity` shows the exact widening line.
    """

    def count_unreceived_minors(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> int:
        """How many allocated minors lie past ``last_received_minor``: the highest minor of this wallet with an output
        seen in a block (0 when none), not the highest minor of an invoice in status ``paid``."""
        return max(wallet.next_minor_index - 1 - last_received_minor, 0)

    def is_past_warning(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> bool:
        warning_minor_gap = wallet.confirmed_lookahead_minor_count - LOOKAHEAD_WARNING_MARGIN_MINOR_COUNT
        return self.count_unreceived_minors(wallet, last_received_minor=last_received_minor) >= warning_minor_gap

    def is_past_refusal(self, wallet: MoneroWalletValue, *, last_received_minor: int) -> bool:
        refusal_minor_gap = wallet.confirmed_lookahead_minor_count - 1
        return self.count_unreceived_minors(wallet, last_received_minor=last_received_minor) >= refusal_minor_gap
