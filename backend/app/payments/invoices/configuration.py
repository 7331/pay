"""Invoice settings (env ``PAY_DEFAULT_DESTINATION_ADDRESS``, ``PAY_OPERATOR_ACCOUNT_IDS``, ``PAY_MINIMUM_REFUND_USD``,
``PAY_MAXIMUM_OPEN_INVOICES_PER_IP``, ``PAY_MAXIMUM_OPEN_INVOICES_PER_IPV6_48``,
``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN``, ``PAY_MAXIMUM_OPEN_INVOICES_PER_ACCOUNT``,
``PAY_PUBLIC_WRITES_PER_MINUTE_PER_IPV6_48``, ``PAY_API_TOKEN_INVOICE_CREATES_PER_MINUTE``,
``PAY_INVOICE_SALT_SEED``)."""

from decimal import Decimal
from functools import lru_cache

from eth_utils import is_address, to_checksum_address
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.invoices.operator_account_ids_parser import OperatorAccountIdsParser

INVOICE_SALT_SEED_BYTES = 32


class InvoiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore", hide_input_in_errors=True)

    # The operator's own payout address. Only invoices paying it get refunds from the operator float; every other
    # receiver keeps an excess or an underpaid amount and settles with its payer (2026-10-09). Empty: no refunds.
    default_destination_address: str = ""
    # The operator's own accounts, by id, comma-separated; order matters. Operator alerts go to the first, and only
    # these accounts' own invoices paying ``default_destination_address`` get float refunds: payout addresses are not
    # verified, so anyone can sign up with the operator's address or make a signed-out invoice paying it. Empty: no
    # account gets operator alerts and no invoice gets float refunds. Read through ``OperatorAccountIdsParser``.
    operator_account_ids_text: str = Field(default="", validation_alias="PAY_OPERATOR_ACCOUNT_IDS")
    # An excess below this is kept, and a refund below it is not offered (PLAN.md section 4).
    minimum_refund_usd: Decimal = Decimal("1.00")
    # Unclosed invoices one client network may have made at once, signed in or not (PLAN.md section 9).
    maximum_open_invoices_per_ip: int = 5
    # The same count over a whole IPv6 /48 (app/shared/client_network.py), on top of the /64's: one holder of a /48
    # has 65,536 /64s. IPv4 has no such bucket.
    maximum_open_invoices_per_ipv6_48: int = 50
    # Unclosed public invoices (made signed out, or by a quantity link's payer) one chain may have at once, whatever
    # networks made them: every open invoice is read on every watcher tick, so this bounds what anonymous makers add
    # to it. Creation past it answers 429 ``public_invoice_capacity_reached``.
    maximum_open_public_invoices_per_chain: int = 2000
    # Invoices made with an API token are capped per account instead (an account's server sits on one data-centre
    # IP): unclosed invoices one account may have when it makes another with a token (2026-10-12).
    maximum_open_invoices_per_account: int = 500
    # `POST /invoices` with an API token, per account per minute (app/rate_limit_middleware.py; 2026-10-12).
    api_token_invoice_creates_per_minute: int = 60
    # Public writes per minute from one IPv6 /48 together, on top of each /64's own budget
    # (app/rate_limit_middleware.py).
    public_writes_per_minute_per_ipv6_48: int = 60
    # 32 bytes as 64 hex digits (`openssl rand -hex 32`). Each new invoice's CREATE2 salt is HMAC-SHA256 of its id
    # under this key (deposit_salts.py), so a deposit can be swept again from the id, its destination and this seed
    # if Postgres is lost. Required, with no default and no random fallback: the API, watcher and CLI refuse to start
    # without it (2026-10-12, PLAN.md section 3). Never logged.
    invoice_salt_seed: SecretStr


class InvoiceConfigurationReader:
    """Reads the invoice settings from the environment and refuses a value the process must not start with."""

    def read_invoice_settings(self) -> InvoiceSettings:
        invoice_settings = InvoiceSettings()
        invoice_settings.default_destination_address = self.checksum_default_destination_address(
            invoice_settings.default_destination_address
        )
        OperatorAccountIdsParser().refuse_invalid_operator_account_ids(invoice_settings.operator_account_ids_text)
        self.refuse_invalid_invoice_salt_seed(invoice_settings.invoice_salt_seed)
        return invoice_settings

    def checksum_default_destination_address(self, default_destination_address: str) -> str:
        if not default_destination_address:
            return ""
        if not is_address(default_destination_address):
            raise ValueError("PAY_DEFAULT_DESTINATION_ADDRESS must be a 0x address")
        return to_checksum_address(default_destination_address)

    def refuse_invalid_invoice_salt_seed(self, invoice_salt_seed: SecretStr) -> None:
        # RFC 2104 section 3: a key shorter than the hash output (32 bytes for SHA-256) is "strongly discouraged".
        try:
            seed_bytes = bytes.fromhex(invoice_salt_seed.get_secret_value())
        except ValueError:
            seed_bytes = b""
        if len(seed_bytes) != INVOICE_SALT_SEED_BYTES:
            raise ValueError("PAY_INVOICE_SALT_SEED must be 64 hex digits (openssl rand -hex 32)")


@lru_cache
def read_invoice_settings() -> InvoiceSettings:
    return InvoiceConfigurationReader().read_invoice_settings()
