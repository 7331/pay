"""Each static deposit address's CREATE2 salt, an HMAC under ``PAY_INVOICE_SALT_SEED`` (PLAN.md section 17). The prefix
keeps it apart from every invoice's salt, and the lengths keep two customers' messages from ever being the same. Keep it
secret, like an invoice's salt."""

import hmac

from pydantic import SecretStr

STATIC_DEPOSIT_SALT_DOMAIN = b"pay-7331 static deposit address v1\x00"
FIELD_LENGTH_BYTES = 2


class StaticDepositSaltDeriver:
    """Derives the CREATE2 salt of a static deposit address from its account, chain and customer reference."""

    def encode_salt_field(self, text: str) -> bytes:
        encoded = text.encode("utf-8")
        return len(encoded).to_bytes(FIELD_LENGTH_BYTES, "big") + encoded

    def derive_static_deposit_salt(
        self, *, account_id: int, chain_key: str, customer_reference: str, invoice_salt_seed: SecretStr
    ) -> bytes:
        """The 32-byte salt of one account's customer on one chain; the seed is the 64 hex digits ``InvoiceSettings``
        checked."""
        message = (
            STATIC_DEPOSIT_SALT_DOMAIN
            + self.encode_salt_field(str(account_id))
            + self.encode_salt_field(chain_key)
            + self.encode_salt_field(customer_reference)
        )
        return hmac.digest(bytes.fromhex(invoice_salt_seed.get_secret_value()), message, "sha256")
