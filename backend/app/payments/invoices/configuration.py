"""Invoice settings (env ``PAY_DEFAULT_DESTINATION_ADDRESS``, ``PAY_OPERATOR_ACCOUNT_IDS``, ``PAY_MINIMUM_REFUND_USD``,
``PAY_MAXIMUM_OPEN_INVOICES_PER_IP``, ``PAY_MAXIMUM_OPEN_INVOICES_PER_IPV6_48``,
``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN``, ``PAY_MAXIMUM_OPEN_INVOICES_PER_ACCOUNT``,
``PAY_PUBLIC_WRITES_PER_MINUTE_PER_IPV6_48``, ``PAY_API_TOKEN_INVOICE_CREATES_PER_MINUTE``,
``PAY_INVOICE_SALT_SEED``)."""

from decimal import Decimal
from typing import Annotated

from eth_utils import is_address, to_checksum_address
from pydantic import Field, GetCoreSchemaHandler, SecretStr
from pydantic_core import core_schema
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

INVOICE_SALT_SEED_BYTES = 32
# accounts.id is a bigint identity, so an id outside 1 .. 2**63 - 1 names no account.
MAXIMUM_ACCOUNT_ID = 2**63 - 1


class OperatorAccountIDsFormat:
    """Annotates ``PAY_OPERATOR_ACCOUNT_IDS``: account ids, comma-separated, read in their order."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[tuple[int, ...]], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_before_validator_function(self.parse, schema=handler(source_type))

    def parse(self, operator_account_ids_text: str) -> tuple[int, ...]:
        account_id_texts = [text for part in operator_account_ids_text.split(",") if (text := part.strip())]
        if not all(
            text.isascii() and text.isdecimal() and 1 <= int(text) <= MAXIMUM_ACCOUNT_ID for text in account_id_texts
        ):
            raise ValueError("PAY_OPERATOR_ACCOUNT_IDS must be comma-separated account ids from 1 to 2**63 - 1")
        account_ids = tuple(int(text) for text in account_id_texts)
        if len(set(account_ids)) != len(account_ids):
            raise ValueError("PAY_OPERATOR_ACCOUNT_IDS lists an account id twice")
        return account_ids


class InvoiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore", hide_input_in_errors=True)

    # The operator's own payout address. Only invoices paying it get refunds from the operator float; every other
    # receiver keeps an excess or an underpaid amount and settles with its payer (2026-10-09). Empty: no refunds.
    default_destination_address: str = ""
    # The operator's own accounts, by id, comma-separated; order matters. Operator alerts go to the first, and only
    # these accounts' own invoices paying ``default_destination_address`` get float refunds: payout addresses are not
    # verified, so anyone can sign up with the operator's address or make a signed-out invoice paying it. Empty: no
    # account gets operator alerts and no invoice gets float refunds.
    operator_account_ids: Annotated[tuple[int, ...], NoDecode, OperatorAccountIDsFormat()] = Field(
        default=(), validate_default=False
    )
    # An excess below this is kept, and a refund below it is not offered.
    minimum_refund_usd: Decimal = Decimal("1.00")
    # Unclosed invoices one client network may have made at once, signed in or not.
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
    # under this key (evm_deposit_service.py), so a deposit can be swept again from the id, its destination and this seed
    # if Postgres is lost. Required, with no default and no random fallback: the API, watcher and CLI do not
    # start without it (2026-10-12). Never logged.
    invoice_salt_seed: SecretStr


class InvoiceConfigurationReader:
    """Reads the invoice settings from the environment and raises for a value the process must not start with."""

    def read_invoice_settings(self) -> InvoiceSettings:
        invoice_settings = InvoiceSettings()
        invoice_settings.default_destination_address = self.checksum_default_destination_address(
            invoice_settings.default_destination_address
        )
        self.raise_if_invoice_salt_seed_is_invalid(invoice_settings.invoice_salt_seed)
        return invoice_settings

    def find_operator_alert_account_id(self, invoice_settings: InvoiceSettings) -> int | None:
        """The account operator alerts go to: the first of ``PAY_OPERATOR_ACCOUNT_IDS``."""
        return next(iter(invoice_settings.operator_account_ids), None)

    def checksum_default_destination_address(self, default_destination_address: str) -> str:
        if not default_destination_address:
            return ""
        if not is_address(default_destination_address):
            raise ValueError("PAY_DEFAULT_DESTINATION_ADDRESS must be a 0x address")
        return to_checksum_address(default_destination_address)

    def raise_if_invoice_salt_seed_is_invalid(self, invoice_salt_seed: SecretStr) -> None:
        # RFC 2104 section 3: a key shorter than the hash output (32 bytes for SHA-256) is "strongly discouraged".
        try:
            seed_bytes = bytes.fromhex(invoice_salt_seed.get_secret_value())
        except ValueError:
            seed_bytes = b""
        if len(seed_bytes) != INVOICE_SALT_SEED_BYTES:
            raise ValueError("PAY_INVOICE_SALT_SEED must be 64 hex digits (openssl rand -hex 32)")
