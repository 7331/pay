// The payer's choices are (network, coin) pairs: "USDC · Arbitrum" and "USDC · Polygon" are two options with two
// estimates, and one tap picks exactly one of them. Everything here keys on the pair, never on the symbol alone.
import type { ChainAsset, InvoiceChain, PaymentOption, PublicInvoice } from "@/lib/api_types"

// An invoice whose coin is picked and listed here; the API then sends its network, deposit address and amounts too.
export type InvoiceWithCoin = PublicInvoice & { asset: ChainAsset; chain: InvoiceChain; deposit_address: string; amount_received: string }

export function invoiceHasCoin(invoice: PublicInvoice): invoice is InvoiceWithCoin {
  return invoice.asset !== null && invoice.chain !== null && invoice.deposit_address !== null && invoice.amount_received !== null
}

// For the screens that only an invoice with a coin reaches.
export function requireInvoiceWithCoin(invoice: PublicInvoice): InvoiceWithCoin {
  if (!invoiceHasCoin(invoice)) throw new Error(`Invoice ${invoice.id} is ${invoice.status} without a coin, network or deposit address.`)
  return invoice
}

// The pair's identity: the network's id, the token's address (native coins have none) and the symbol.
export function buildPaymentOptionKey(option: Pick<PaymentOption, "chain" | "asset">): string {
  return `${option.chain.id}:${option.asset.token_address?.toLowerCase() ?? "native"}:${option.asset.symbol}`
}

// More than one network on offer: rows then name theirs ("USDC · Arbitrum"). One network keeps the plain coin rows.
export function paymentOptionsSpanNetworks(options: PaymentOption[]): boolean {
  return new Set(options.map((option) => option.chain.id)).size > 1
}

export function describePaymentOptionLabel(option: PaymentOption, showsNetwork: boolean): string {
  return showsNetwork ? `${option.asset.symbol} · ${option.chain.name}` : option.asset.symbol
}

// Each coin on offer once, whatever the networks it is on.
export function listSymbolsOfPaymentOptions(options: PaymentOption[]): string[] {
  return [...new Set(options.map((option) => option.asset.symbol))]
}

// The coins an invoice takes: the picked one, else every coin still to pick from.
export function listOfferedSymbols(invoice: Pick<PublicInvoice, "asset" | "payment_options">): string[] {
  return invoice.asset ? [invoice.asset.symbol] : listSymbolsOfPaymentOptions(invoice.payment_options)
}

// Rows grouped by coin (the same coin on every network side by side), coins and networks in the server's order.
export function groupPaymentOptionsByCoin(options: PaymentOption[]): PaymentOption[] {
  return listSymbolsOfPaymentOptions(options).flatMap((assetSymbol) => options.filter((option) => option.asset.symbol === assetSymbol))
}

// What the payer picks from on `/i/`: an invoice whose pair is already fixed (committed in another tab, or one pair
// only) offers that pair alone, asking what is left to send; otherwise every pair the API offers.
export function listInvoicePaymentOptions(invoice: PublicInvoice): PaymentOption[] {
  if (!invoiceHasCoin(invoice)) return groupPaymentOptionsByCoin(invoice.payment_options)
  return [{ chain: invoice.chain, asset: invoice.asset, amount: invoice.amount_remaining }]
}

// How long this chain's `finalized` tag usually takes, from its `expected_finality_seconds` (about 15 minutes on
// Arbitrum, https://docs.arbitrum.io/how-arbitrum-works/reference/finality-and-reorgs): null when it is quick (under
// two minutes, Polygon's few seconds), else whole minutes, rounded up to 5 above 5. The copy says "usually" and "about";
// it never promises a time.
export function readUsualFinalityMinutes({ expected_finality_seconds: waitSeconds }: InvoiceChain): number | null {
  if (waitSeconds < 120) return null
  const waitMinutes = Math.ceil(waitSeconds / 60)
  return waitMinutes <= 5 ? waitMinutes : Math.ceil(waitMinutes / 5) * 5
}
