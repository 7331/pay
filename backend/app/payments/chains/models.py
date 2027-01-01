"""A chain's public facts as read from backend/chains.toml; every domain reads chains through these.

``GET /api/v1/chains`` and the chain and asset objects the invoice resource embeds.
"""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.payments.chains.configuration import MAXIMUM_INVOICE_LIFETIME_SECONDS
from app.payments.chains.enums import ChainKind, ChainStatus, MoneroNetwork, OperatorKeyRole
from app.shared.models import APIResponse

InvoiceLifetimeSeconds = Annotated[int, Field(ge=5 * 60, le=MAXIMUM_INVOICE_LIFETIME_SECONDS)]
# A JSON number or a decimal string, at most two decimals.
AccuracyPercent = Annotated[Decimal, Field(ge=0, le=5, max_digits=4, decimal_places=2)]


class AssetConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    name: str
    # Whose logo the coin wears; nothing else is read from CoinGecko. None: it has no logo.
    coingecko_id: str | None = None
    decimals: int
    # Places a quote is rounded up to, so the amount stays short enough to type.
    quote_decimals: int
    # None for the chain's native coin.
    token_address: str | None
    usd_feed: str
    # The ``usd_feed``'s own Chainlink heartbeat and the oldest answer of it a price may use. chains.toml may leave
    # them out: the loader (enabled_chains.py) fills in the chain's ``price_feed_heartbeat_seconds`` and
    # ``maximum_price_age_seconds``. Set only for a slow feed (XMR/USD: 24 h or 1% deviation, 2026-10-14).
    price_feed_heartbeat_seconds: int
    maximum_price_age_seconds: int
    # A USD stablecoin priced at exactly 1 USD while its feed stays near the peg (``price_quotes``).
    usd_peg: bool = False
    # Below this a deposit is not worth a sweep's gas: no invoice is made for less, and a deposit that was swept once
    # is not swept again for less (dust griefing, 2026-10-09).
    minimum_sweep_amount: Decimal


class TopUpRule(BaseModel):
    """How the treasury Safe keeps one operator key role funded in one asset (settlements'
    ``operator_key_maintenance_service.py``): a key below ``low_amount`` pulls itself back to ``target_amount``
    through its Allowance Module allowance of ``daily_allowance_amount`` a day. Amounts in token units."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: OperatorKeyRole
    asset_symbol: str
    low_amount: Decimal
    target_amount: Decimal
    daily_allowance_amount: Decimal


class TreasuryConfiguration(BaseModel):
    """The treasury Safe that funds the operator keys through Safe's Allowance Module.
    The Safe v1.4.1 deployment addresses are what ``treasury create-safe`` and ``treasury setup-transactions`` use."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # None: treasury off (no top-ups, no treasury returns).
    treasury_safe_address: str | None
    # None where the module is not deployed: the treasury cannot be turned on there.
    allowance_module_address: str | None
    safe_singleton_address: str
    safe_proxy_factory_address: str
    safe_fallback_handler_address: str
    top_up_rules: list[TopUpRule]


class ChainConfiguration(BaseModel):
    """What every chain kind has: its name, its assets and how they are priced (a Chainlink feed over an EVM RPC,
    for XMR too). ``EVMChainConfiguration`` and ``MoneroChainConfiguration`` add the rest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    name: str
    kind: ChainKind
    explorer_url: str
    # The watcher tick (EVM) or the scanner poll (Monero).
    poll_interval_seconds: float
    # The EUR/USD feed's and, unless an asset sets its own, each asset feed's limits (``AssetConfiguration``).
    maximum_price_age_seconds: int
    # The feeds' Chainlink heartbeat: an answer older than this plus a grace minute is a stalled feed for reconcile
    # and the operator alerts (2026-10-12), well before `maximum_price_age_seconds` stops quotes.
    price_feed_heartbeat_seconds: int
    # Empty: the chain's own endpoints (EVM only; a Monero chain always names its price endpoints).
    price_rpc_urls: list[str]
    price_chain_id: int
    eur_usd_feed: str
    # The rollup's L2 Sequencer Uptime Feed (Chainlink, https://docs.chain.link/data-feeds/l2-sequencer-feeds): while it
    # answers 1 (down), or for an hour after it came back, no price of this chain is used (``chainlink_api``). None
    # where the chain has none (Polygon, Monero, and a fork that reads a rollup's feeds on its own: the fork's own
    # entry names it).
    sequencer_uptime_feed: str | None = None
    assets: list[AssetConfiguration]
    # How often the watcher and the API look for problems to alert the operator to, and the watcher after the operator
    # keys. Only the forks set it, so an end-to-end run does not wait out whole minutes.
    operator_check_interval_seconds: float = 60
    # The payment window and accepted shortfall of an invoice whose maker and account set none. It is paid once the
    # shortfall is at most this share of the amount (Cryptomus `accuracy_payment_percent`).
    default_invoice_lifetime_seconds: InvoiceLifetimeSeconds = 30 * 60
    default_accuracy_percent: AccuracyPercent = Decimal("1.0")


class EVMChainConfiguration(ChainConfiguration):
    kind: ChainKind = ChainKind.EVM
    chain_id: int
    # Nodes anyone may run: no payment counts on one provider's word, so at least two providers unless a node below is
    # trusted.
    rpc_urls: list[str]
    # The operator's own nodes, asked first and believed alone.
    trusted_rpc_urls: list[str] = []
    finality_tag: str
    # The rescan's two tiers (chain_watcher/rescan_service.py, 2026-10-13): deposits whose invoice is younger than
    # `recent_deposit_window_seconds` or not closed yet are reread every `rescan_interval_seconds`, every other one
    # every `old_deposit_rescan_interval_seconds`.
    rescan_interval_seconds: float
    recent_deposit_window_seconds: float
    old_deposit_rescan_interval_seconds: float
    # The static deposit scan's two tiers (chain_watcher/static_deposit_scan_service.py): addresses
    # made or paid within `static_deposit_hot_window_seconds` are read every `static_deposit_hot_scan_interval_seconds`,
    # every other one every `static_deposit_cold_scan_interval_seconds`. Only the forks set them, to see a cold pass.
    static_deposit_hot_scan_interval_seconds: float = 60
    static_deposit_hot_window_seconds: float = 86400
    static_deposit_cold_scan_interval_seconds: float = 1200
    # Two aggregate3 eth_calls of 500 a tick, both tiers together: 100 addresses with Polygon's 10 coins.
    static_deposit_maximum_balance_calls_per_tick: int = Field(default=1_000, ge=1)
    # How many deposit addresses one eth_getLogs filter names.
    addresses_per_log_filter: int = Field(default=100, ge=1)
    # An endpoint that cannot serve this many blocks a read would make a catch-up crawl, so the next one is tried. Five
    # such ranges a tick still outrun Polygon's 2 s blocks many times over.
    minimum_log_range_blocks: int = Field(default=100, ge=1)
    # Gwei as a decimal, since a rollup's fees are fractions of one (Arbitrum One's base fee is 0.02 gwei, 2026-10-14).
    minimum_priority_fee_gwei: Decimal
    fee_bump_after_seconds: int
    # No attempt is signed above this fee cap; bumps stop below it.
    maximum_fee_per_gas_gwei: Decimal
    # The average time between blocks. Every "about N blocks" threshold of the watcher is written in seconds and turned
    # into blocks with this: Polygon 2, Arbitrum One 0.25.
    seconds_per_block: Decimal
    # How long `finalized` usually trails the moment a payment is mined: Polygon 2 to 5 s, Arbitrum One about 15 minutes
    # (the batch's post plus Ethereum finality). Only the payer's confirming screen and the alert ages read it; money
    # moves on the `finalized` tag itself.
    expected_finality_seconds: int
    # None until the factory is deployed; invoices cannot be made on such a chain.
    factory_address: str | None
    treasury: TreasuryConfiguration


class MoneroNodeConfiguration(BaseModel):
    """One restricted-RPC node. Two nodes of one ``operator`` count once toward the cross-check, and a trusted one, the
    operator's own, is enough alone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str
    operator: str
    is_trusted: bool = False


class MoneroChainConfiguration(ChainConfiguration):
    """A Monero chain: the receiver's own wallet is the destination, so there is no factory, no
    sweep, no operator key and no treasury, and the server holds view keys only."""

    kind: ChainKind = ChainKind.MONERO
    network: MoneroNetwork
    nodes: list[MoneroNodeConfiguration]
    # The enabled EVM chain whose RPC client reads the feeds (``polygon``); its chain id must equal
    # ``price_chain_id``. When it is not enabled, ``price_rpc_urls`` get their own client. Never a fork: an anvil
    # fork shares chain id 137 but its feeds stand still.
    price_chain_key: str
    # Confirmations at which money moves: mainnet 10 (the consensus spend lock), stagenet 2 for the end-to-end run.
    confirmations_final: int
    # Late payments: the sidecar keeps watching a replaced wallet, and the watcher marks money that
    # reaches a closed invoice late, while the invoice closed less than this long ago.
    recent_deposit_window_seconds: float = 86400


class ChainAsset(APIResponse):
    symbol: str
    name: str
    decimals: int
    token_address: str | None
    # An image on this gateway's own origin; null on a coin without one. Show the symbol when it does not load.
    logo_url: str | None


class InvoiceChain(APIResponse):
    """A chain as an invoice, a payment option or a deposit address names it."""

    # The network's name in this API, such as `polygon`: what every `chain_id` field takes and answers.
    id: str
    name: str
    kind: ChainKind
    # The EIP-155 number a wallet switches to; null on a Monero chain, which has none.
    evm_chain_id: int | None
    explorer_url: str
    # How long a payment on this chain usually takes to count: the payer's confirming screen says "usually within ..."
    # from it. Polygon 5, Arbitrum One 900, Monero its confirmations times its block time.
    expected_finality_seconds: int
    # A Monero chain's confirmations at which money moves before an account's own setting; null on an EVM chain, which
    # waits for its `finalized` tag instead.
    required_confirmations: int | None


class ListedChainResponse(InvoiceChain):
    """One entry of ``GET /chains``: the chain, its coins and the ones a new invoice starts with ticked."""

    # `delayed`: this server has trouble reading the network, so a payment on it counts later than usual. Null while the
    # status itself cannot be read.
    status: ChainStatus | None
    assets: list[ChainAsset]
    # The coins a new invoice starts with ticked (signed out, or an account that saved none).
    default_accepted_assets: list[str]
    # The payment window (seconds) and accepted shortfall (percent, a decimal string) an invoice on this chain takes
    # when neither its maker nor its account set one.
    default_invoice_lifetime_seconds: int
    default_underpayment_tolerance_percent: str


class ChainListResponse(APIResponse):
    """Every chain at once: ``next_cursor`` is always null."""

    items: list[ListedChainResponse]
    next_cursor: str | None
