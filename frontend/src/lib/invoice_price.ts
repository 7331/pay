// What an invoice, payment link or schedule asks: money (USD or EUR, a live quote turns it into coins) or an exact
// amount of one coin.
import { formatDecimalForDisplay, formatFiatAmount } from "@/lib/amount_formatting"
import type { PublicInvoice } from "@/lib/api_types"

export const moneyCurrencyCodes = ["USD", "EUR"] as const
type MoneyCurrencyCode = (typeof moneyCurrencyCodes)[number]

export function isMoneyCurrency(currency: string): currency is MoneyCurrencyCode {
  return moneyCurrencyCodes.some((currencyCode) => currencyCode === currency)
}

// "$5.00" or "2.5 POL"; the coin alone when the price has no amount (an invoice asking a coin this site no longer lists).
export function formatPrice(price: { amount: string | null; currency: string }): string {
  if (price.amount === null) return price.currency
  return isMoneyCurrency(price.currency) ? formatFiatAmount(price.amount, price.currency) : `${formatDecimalForDisplay(price.amount)} ${price.currency}`
}

export function invoiceIsPricedInMoney(invoice: Pick<PublicInvoice, "price">): boolean {
  return isMoneyCurrency(invoice.price.currency)
}
