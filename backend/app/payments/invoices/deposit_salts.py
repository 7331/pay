"""Each invoice's CREATE2 salt, an HMAC of its id under ``PAY_INVOICE_SALT_SEED``, so the seed gives it back when
Postgres is lost (PLAN.md section 3). Keep a salt secret: anyone who has it can sweep that deposit before the watcher
has counted the money, though only to its own destination."""

import hmac

from pydantic import SecretStr


class InvoiceSaltDeriver:
    """Derives an invoice's CREATE2 salt from its id."""

    def derive_invoice_salt(self, invoice_id: str, *, invoice_salt_seed: SecretStr) -> bytes:
        """The 32-byte salt of ``invoice_id``; the seed is the 64 hex digits ``InvoiceConfigurationReader``
        checked."""
        return hmac.digest(bytes.fromhex(invoice_salt_seed.get_secret_value()), invoice_id.encode("ascii"), "sha256")
