// Amounts are decimal strings from the API. Base-unit math is BigInt string math, never floats; display rounds to at
// most six places and shows at least two ("5" reads "5.00").
import type { PublicInvoice } from "@/lib/api_types"

const plainDecimalPattern = /^\d+(\.\d+)?$/

function splitDecimal(decimalText: string): [string, string] {
  const point = decimalText.indexOf(".")
  return point === -1 ? [decimalText, ""] : [decimalText.slice(0, point), decimalText.slice(point + 1)]
}

// "1.5" with 18 decimals gives 1500000000000000000n.
export function convertDecimalToBaseUnits(decimalText: string, decimals: number): bigint {
  const trimmedDecimal = decimalText.trim()
  if (!plainDecimalPattern.test(trimmedDecimal)) throw new Error(`Not a plain decimal amount: ${decimalText}`)
  const [wholePart, fractionPart] = splitDecimal(trimmedDecimal)
  const fractionWithoutTrailingZeros = fractionPart.replace(/0+$/, "")
  if (fractionWithoutTrailingZeros.length > decimals) throw new Error(`More than ${decimals} decimal places: ${decimalText}`)
  return BigInt(wholePart + fractionWithoutTrailingZeros.padEnd(decimals, "0"))
}

// 1500000000000000000n with 18 decimals gives "1.5".
export function convertBaseUnitsToDecimal(baseUnits: bigint, decimals: number): string {
  const isNegative = baseUnits < 0n
  const digits = (isNegative ? -baseUnits : baseUnits).toString().padStart(decimals + 1, "0")
  const wholePart = digits.slice(0, digits.length - decimals)
  const fractionPart = digits.slice(digits.length - decimals).replace(/0+$/, "")
  return (isNegative ? "-" : "") + wholePart + (fractionPart ? `.${fractionPart}` : "")
}

export function countDecimalPlaces(decimalText: string): number {
  const pointIndex = decimalText.indexOf(".")
  return pointIndex === -1 ? 0 : decimalText.length - pointIndex - 1
}

// The exact sum of decimal strings, whatever number of places each has.
export function sumDecimals(decimalTexts: string[]): string {
  const placeCount = Math.max(...decimalTexts.map(countDecimalPlaces))
  const sumInBaseUnits = decimalTexts.reduce((sum, decimalText) => sum + convertDecimalToBaseUnits(decimalText, placeCount), 0n)
  return convertBaseUnitsToDecimal(sumInBaseUnits, placeCount)
}

// The most fraction digits an amount shows; copies and links keep the exact API string.
const maximumDisplayedDecimalPlaces = 6

// "12345.678" reads "12,345.678"; "5" reads "5.00"; "40.000066726951455907" reads "40.000067" (half up, BigInt). A
// shorter fraction keeps its own width, trailing zeros included, so amounts padded to the same places stay aligned.
export function formatDecimalForDisplay(decimalText: string): string {
  return formatDecimalWithRounding(decimalText, "half_up")
}

// An amount the payer must send rounds up, never down: someone who types the shown figure instead of copying must
// not come up short (WBTC quotes 7 places; display stops at 6). Copy still gives the exact API string.
export function formatAmountToSendForDisplay(decimalText: string): string {
  return formatDecimalWithRounding(decimalText, "up")
}

function formatDecimalWithRounding(decimalText: string, rounding: "half_up" | "up"): string {
  let [wholePart, fractionPart] = splitDecimal(decimalText)
  if (fractionPart.length > maximumDisplayedDecimalPlaces) {
    const droppedDigits = fractionPart.slice(maximumDisplayedDecimalPlaces)
    const roundsUp = rounding === "up" ? /[1-9]/.test(droppedDigits) : droppedDigits.charAt(0) >= "5"
    const scaledAmount = BigInt(wholePart + fractionPart.slice(0, maximumDisplayedDecimalPlaces)) + (roundsUp ? 1n : 0n)
    const scaledDigits = scaledAmount.toString().padStart(maximumDisplayedDecimalPlaces + 1, "0")
    wholePart = scaledDigits.slice(0, -maximumDisplayedDecimalPlaces)
    fractionPart = scaledDigits.slice(-maximumDisplayedDecimalPlaces)
  }
  return `${BigInt(wholePart).toLocaleString("en-US")}.${fractionPart.padEnd(2, "0")}`
}

// USD or EUR. Fiat arrives as 2-decimal strings; Number is exact enough to show cents.
export function formatFiatAmount(amountText: string, currencyCode: string): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: currencyCode }).format(Number(amountText))
}

// "0x1234567890abcdef…" reads "0x1234…cdef": an address, a transaction hash or a Monero address without its middle.
export function shortenMiddle(longText: string, { keptAtStart = 6, keptAtEnd = 4 } = {}): string {
  if (longText.length <= keptAtStart + keptAtEnd + 1) return longText
  return `${longText.slice(0, keptAtStart)}…${longText.slice(-keptAtEnd)}`
}

// Monero wallets show an address's first and last six characters: "8Bx4k2…Yq7rWd".
export const moneroAddressEnds = { keptAtStart: 6, keptAtEnd: 6 }

export const addressPattern = /^0x[0-9a-fA-F]{40}$/

export function buildExplorerTransactionUrl(explorerUrl: string, transactionHash: string): string {
  return `${explorerUrl.replace(/\/+$/, "")}/tx/${transactionHash}`
}

// What the chain has shown: the final amount plus every payment not final yet (while `confirming` the API's
// `amount_received` is still "0" and the money seen is only in `payments`); null with nothing seen.
export function sumSeenAmount(invoice: PublicInvoice): string | null {
  if (invoice.amount_received === null) return null
  const seenAmount = sumDecimals([invoice.amount_received, ...invoice.payments.filter((payment) => !payment.is_final).map((payment) => payment.amount)])
  return Number(seenAmount) > 0 ? seenAmount : null
}

// "5.00 USDC": an amount in the invoice's own coin; null without the amount or the coin (none picked yet, or one this
// site no longer lists).
export function formatInvoiceCoinAmount(invoice: Pick<PublicInvoice, "asset">, amount: string | null): string | null {
  return amount === null || !invoice.asset ? null : `${formatDecimalForDisplay(amount)} ${invoice.asset.symbol}`
}
