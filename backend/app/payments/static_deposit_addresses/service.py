"""An account's static deposit addresses. Asking again for the same customer and chain returns the
address already made, also when two requests come at once. There is no off switch, because nobody can stop money
arriving on the chain."""

from collections.abc import Sequence
from decimal import Decimal
import hmac
from http import HTTPStatus

from fastapi import HTTPException
import structlog

from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import ChainConfiguration
from app.payments.chains.service import present_chain
from app.payments.invoices.service import InvoiceService
from app.payments.static_deposit_addresses.enums import StaticDepositAddressErrorCode, UncreditedReason
from app.payments.static_deposit_addresses.models import (
    CreateDepositAddressRequest,
    DepositAddressPageResponse,
    DepositAddressPayment,
    DepositAddressResponse,
    StaticDepositAddressTotals,
)
from app.payments.static_deposit_addresses.repository import StaticDepositAddressRepository
from app.payments.static_deposit_addresses.tables import StaticDepositAddress, StaticDepositPayment
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import generate_public_id
from app.shared.page_cursor_codec import PageCursorCodec

logger = structlog.get_logger(__name__)

# Keeps a static deposit address's salt apart from every invoice's, which the same seed makes.
STATIC_DEPOSIT_SALT_DOMAIN = b"pay-7331 static deposit address v1\x00"
FIELD_LENGTH_BYTES = 2
PAYMENTS_PER_STATIC_DEPOSIT_ADDRESS = 100
NO_TOTALS = StaticDepositAddressTotals(received_usd=Decimal("0.00"), payment_count=0, last_payment_at=None)


class StaticDepositAddressService:
    """An account's static deposit addresses and how the API shows them and their payments, on one session."""

    def __init__(self, invoice_service: InvoiceService, *, maximum_addresses: int = 1_000) -> None:
        self.repository = StaticDepositAddressRepository(session=invoice_service.repository.session)
        self.invoice_service = invoice_service
        self.chains_service = invoice_service.chains_service
        self.maximum_addresses = maximum_addresses

    def present_payment(
        self, payment: StaticDepositPayment, *, chain: ChainConfiguration | None
    ) -> DepositAddressPayment:
        asset = ChainFactsService().find_asset(chain, symbol=payment.asset_symbol) if chain is not None else None
        return DepositAddressPayment(
            id=payment.public_id,
            asset_symbol=payment.asset_symbol,
            amount=DecimalAmountFormatter().format_base_units(payment.amount_base_units, decimals=asset.decimals)
            if asset is not None
            else None,
            value_usd=payment.amount_usd,
            asset_price_usd=payment.asset_price_usd,
            is_credited=payment.credited,
            uncredited_reason=UncreditedReason(payment.uncredited_reason)
            if payment.uncredited_reason is not None
            else None,
            transaction_hash=payment.transaction_hash,
            from_address=payment.sender,
            block_number=payment.block_number,
            created_at=payment.created_at,
        )

    def present(
        self,
        static_deposit_address: StaticDepositAddress,
        *,
        totals: StaticDepositAddressTotals,
        payments: Sequence[StaticDepositPayment] = (),
    ) -> DepositAddressResponse:
        chain = self.chains_service.chains_by_key.get(static_deposit_address.chain_key)
        return DepositAddressResponse(
            id=static_deposit_address.id,
            customer_reference=static_deposit_address.customer_reference,
            chain=present_chain(chain) if chain is not None else None,
            asset_symbols=list(static_deposit_address.assets),
            address=static_deposit_address.deposit_address,
            destination_address=static_deposit_address.destination_address,
            is_sweep_blocked=static_deposit_address.sweep_blocked,
            total_received_usd=totals.received_usd,
            payment_count=totals.payment_count,
            last_payment_at=totals.last_payment_at,
            created_at=static_deposit_address.created_at,
            payments=[self.present_payment(payment, chain=chain) for payment in payments],
        )

    async def present_with_totals(
        self, static_deposit_address: StaticDepositAddress, *, payments: Sequence[StaticDepositPayment] = ()
    ) -> DepositAddressResponse:
        totals_by_id = await self.repository.read_totals([static_deposit_address.id])
        return self.present(
            static_deposit_address, totals=totals_by_id.get(static_deposit_address.id, NO_TOTALS), payments=payments
        )

    def encode_salt_field(self, text: str) -> bytes:
        encoded = text.encode("utf-8")
        return len(encoded).to_bytes(FIELD_LENGTH_BYTES, "big") + encoded

    def derive_static_deposit_salt(self, account_id: int, *, chain_key: str, customer_reference: str) -> bytes:
        """The 32-byte CREATE2 salt of one account's customer on one chain, an HMAC under ``PAY_INVOICE_SALT_SEED`` (64
        hex digits, ``InvoiceSettings`` checked). The lengths keep two customers' messages from ever being the same.
        Keep it secret, like an invoice's salt."""
        message = (
            STATIC_DEPOSIT_SALT_DOMAIN
            + self.encode_salt_field(str(account_id))
            + self.encode_salt_field(chain_key)
            + self.encode_salt_field(customer_reference)
        )
        invoice_salt_seed = self.invoice_service.wiring.invoice_settings.invoice_salt_seed
        return hmac.digest(bytes.fromhex(invoice_salt_seed.get_secret_value()), message, "sha256")

    async def create_static_deposit_address(
        self,
        creation_request: CreateDepositAddressRequest,
        *,
        account_access: AccountAccess | AccountAPITokenAccess,
    ) -> DepositAddressResponse:
        """The account's address for the customer on the chain: the one already made, or a new one."""
        chain_key = (
            creation_request.chain_id
            if creation_request.chain_id is not None
            else next(
                iter(
                    self.invoice_service.invoice_offers.resolve_requested_assets(
                        None, accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain
                    )
                )
            )
        )
        chain = self.chains_service.get_evm_chain(chain_key)
        if chain.key not in self.invoice_service.wiring.factory_clients:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        account_id = account_access.account_id
        await self.repository.lock_account_creations(account_id)
        if (
            existing := await self.repository.find_by_customer_reference(
                account_id, chain_key=chain.key, customer_reference=creation_request.customer_reference
            )
        ) is not None:
            return await self.present_with_totals(existing)
        if not (saved_asset_symbols := account_access.accepted_asset_symbols_by_chain[chain.key]):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_TURNED_OFF)
        if await self.repository.count_account_static_deposit_addresses(account_id) >= self.maximum_addresses:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=StaticDepositAddressErrorCode.DEPOSIT_ADDRESS_LIMIT_REACHED
            )
        if creation_request.asset_symbols is not None:
            for symbol in creation_request.asset_symbols:
                self.chains_service.get_asset(chain.key, symbol=symbol)
            asset_symbols = ChainFactsService().order_accepted_asset_symbols(
                chain, asset_symbols=creation_request.asset_symbols
            )
        else:
            asset_symbols = saved_asset_symbols
        destination_address, _ = await self.invoice_service.evm_deposit_service.check_destination(
            account_access.payout_address,
            chains=[chain],
            allow_contract_destination=creation_request.allow_contract_destination,
            defaulted_chains=False,
            session=self.repository.session,
        )
        deposit_salt = self.derive_static_deposit_salt(
            account_id, chain_key=chain.key, customer_reference=creation_request.customer_reference
        )
        predicted = await self.invoice_service.evm_deposit_service.predict_deposit(
            destination_address, chain=chain, invoice_salt=deposit_salt
        )
        static_deposit_address = StaticDepositAddress(
            id=generate_public_id("sda_"),
            account_id=account_id,
            chain_key=chain.key,
            customer_reference=creation_request.customer_reference,
            assets=asset_symbols,
            deposit_salt=deposit_salt,
            deposit_address=predicted.deposit_address,
            destination_address=destination_address,
        )
        await self.repository.insert_static_deposit_address(static_deposit_address)
        await self.repository.session.refresh(static_deposit_address)
        logger.info(
            "Static deposit address created",
            static_deposit_address_id=static_deposit_address.id,
            account_id=account_id,
            chain_key=chain.key,
            deposit_address=static_deposit_address.deposit_address,
            destination_address=destination_address,
        )
        return self.present(static_deposit_address, totals=NO_TOTALS)

    async def get_account_static_deposit_address(
        self, static_deposit_address_id: str, *, account_id: int
    ) -> StaticDepositAddress:
        static_deposit_address = await self.repository.find_static_deposit_address(static_deposit_address_id)
        if static_deposit_address is None or static_deposit_address.account_id != account_id:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=StaticDepositAddressErrorCode.DEPOSIT_ADDRESS_NOT_FOUND
            )
        return static_deposit_address

    async def read_static_deposit_address(
        self, static_deposit_address_id: str, *, account_id: int
    ) -> DepositAddressResponse:
        static_deposit_address = await self.get_account_static_deposit_address(
            static_deposit_address_id, account_id=account_id
        )
        payments = await self.repository.list_payments(
            static_deposit_address.id, limit=PAYMENTS_PER_STATIC_DEPOSIT_ADDRESS
        )
        return await self.present_with_totals(static_deposit_address, payments=payments)

    async def list_static_deposit_addresses(
        self,
        account_id: int,
        *,
        chain_key: str | None,
        customer_reference: str | None,
        customer_reference_prefix: str | None,
        page_limit: int,
        cursor: str | None,
    ) -> DepositAddressPageResponse:
        if customer_reference is not None and customer_reference_prefix is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CONFLICTING_FIELDS)
        if chain_key is not None:
            self.chains_service.get_chain(chain_key)
        static_deposit_addresses = await self.repository.list_account_static_deposit_addresses(
            account_id,
            chain_key=chain_key,
            customer_reference=customer_reference,
            customer_reference_prefix=customer_reference_prefix,
            after=PageCursorCodec().decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        page = static_deposit_addresses[:page_limit]
        totals_by_id = await self.repository.read_totals([row.id for row in page])
        return DepositAddressPageResponse(
            items=[self.present(row, totals=totals_by_id.get(row.id, NO_TOTALS)) for row in page],
            next_cursor=PageCursorCodec().encode_next_cursor(
                [(row.created_at, row.id) for row in static_deposit_addresses], page_limit=page_limit
            ),
        )
