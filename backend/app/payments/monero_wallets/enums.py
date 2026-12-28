"""The closed sets of the monero wallets domain."""

from enum import StrEnum


class MoneroWalletErrorCode(StrEnum):
    """Why a request about a Monero wallet fails: the answer's ``detail``."""

    # Not a standard primary address of the chain's network (checksum, length or network prefix).
    MONERO_ADDRESS_INVALID = "monero_address_invalid"
    # Another account holds (or held) this address on this chain: its minors are that account's, and a second row would
    # derive subaddresses its invoices already use.
    MONERO_ADDRESS_TAKEN = "monero_address_taken"
    # Too many subaddresses past the last one with a received output: the receiver's wallet would stop seeing the next
    # payment, and that money would burn (PLAN.md section 14).
    MONERO_LOOKAHEAD_EXHAUSTED = "monero_lookahead_exhausted"
    # The private view key does not belong to the address: a ``a*G == A`` mismatch would derive subaddresses nobody can
    # spend, so payers' money would burn.
    MONERO_VIEW_KEY_MISMATCH = "monero_view_key_mismatch"
    # Another change of the account's Monero wallet landed at the same moment and left a different wallet active.
    MONERO_WALLET_CHANGE_CONFLICT = "monero_wallet_change_conflict"
    # XMR invoices need the account's wallet.
    MONERO_WALLET_MISSING = "monero_wallet_missing"
    # The address is the active wallet's already (the same address means the same view key).
    MONERO_WALLET_UNCHANGED = "monero_wallet_unchanged"
