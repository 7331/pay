// The signed-in account's invoice options on `/`: their defaults, their checks (each wrong one gets its own sentence
// under its field) and the short summary `/` shows of the changed ones. Time to pay and the shortfall start empty,
// "Network default": nothing is sent, and each network takes the account's setting for it, else the server's. Only an
// empty field means the default, so minutes the browser could not read are a field error.
import type { ChainAsset, ScheduleInterval } from "@/lib/api_types"
import { isMoneyCurrency } from "@/lib/invoice_price"

// "Never" makes one invoice; the others make a schedule (`POST /api/v1/schedules`) that makes a new one each day, week
// or month from now, for the account to send its payer.
export const repeatIntervalChoices: { value: "" | ScheduleInterval; label: string }[] = [
  { value: "", label: "Never" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "monthly", label: "Monthly" },
]
export const maximumPayerQuantity = 1000
export const minimumLifetimeMinutes = 5
export const maximumLifetimeMinutes = 720

// Time-to-pay presets read faster than minutes; the minutes field under them takes any whole number from 5 to 720.
export const lifetimePresets = [
  { minutes: "15", label: "15 min" },
  { minutes: "30", label: "30 min" },
  { minutes: "60", label: "1 h" },
  { minutes: "180", label: "3 h" },
  { minutes: "720", label: "12 h" },
]

export interface InvoiceOptions {
  currencyCode: string
  lifetimeMinutesText: string
  // The minutes field holds text its browser could not read as a number (`validity.badInput`), so its value reads "".
  lifetimeMinutesTextIsUnreadable: boolean
  // 1 makes a one-off invoice; more makes a quantity link that many payers pay, each once.
  payerQuantityText: string
  // "" for a one-off invoice.
  repeatInterval: "" | ScheduleInterval
  returnUrl: string
  // A `datetime-local` value, "" for no deadline.
  underpaidOpenUntilLocal: string
  underpaymentTolerancePercentText: string
  orderId: string
  metadataText: string
  allowContractDestination: boolean
}

export const defaultInvoiceOptions: InvoiceOptions = {
  currencyCode: "USD",
  lifetimeMinutesText: "",
  lifetimeMinutesTextIsUnreadable: false,
  payerQuantityText: "1",
  repeatInterval: "",
  returnUrl: "",
  underpaidOpenUntilLocal: "",
  underpaymentTolerancePercentText: "",
  orderId: "",
  metadataText: "",
  allowContractDestination: false,
}

// Each checked option and its input's id, in the sheet's order, so the first wrong one is the first in the sheet.
export const invoiceOptionInputIds = {
  payerQuantity: "quantity_input",
  repeatInterval: "repeat_interval_never",
  lifetimeMinutes: "lifetime_minutes_input",
  returnUrl: "return_url_input",
  underpaidOpenUntil: "underpaid_open_until_input",
  underpaymentTolerancePercent: "underpayment_tolerance_percent_input",
  metadata: "metadata_input",
} as const
export type InvoiceOptionFieldName = keyof typeof invoiceOptionInputIds
export type InvoiceOptionFieldErrors = Partial<Record<InvoiceOptionFieldName, string>>

export interface CheckedInvoiceOptions {
  payerQuantity: number
  repeatInterval: ScheduleInterval | undefined
  // undefined for "Network default".
  lifetimeSeconds: number | undefined
  underpaymentTolerancePercent: string | undefined
  // undefined for an empty field: JSON.stringify drops it, so it isn't sent.
  underpaidOpenUntil: string | undefined
  returnUrl: string | undefined
  orderId: string | undefined
  metadata: unknown
  allowContractDestination: true | undefined
}

// A whole number from 1 to 1000, else null.
export function readPayerQuantity(payerQuantityText: string): number | null {
  const trimmedQuantity = payerQuantityText.trim()
  if (!/^\d+$/.test(trimmedQuantity)) return null
  const payerQuantity = Number(trimmedQuantity)
  return payerQuantity >= 1 && payerQuantity <= maximumPayerQuantity ? payerQuantity : null
}

// What a quantity link can't carry; the quantity field says so.
function describePayerQuantityProblem(options: InvoiceOptions, payerQuantity: number | null): string {
  if (payerQuantity === null) return `A whole number from 1 to ${maximumPayerQuantity}.`
  if (payerQuantity === 1) return ""
  if (!isMoneyCurrency(options.currencyCode)) return "A link for several payers is priced in USD or EUR."
  if (options.orderId.trim() || options.metadataText.trim() || options.underpaidOpenUntilLocal) {
    return "Top-ups open until, order id and metadata are for one-off invoices only."
  }
  return ""
}

// What a repeating invoice can't carry; the repeat field says so. Its order id is a prefix of each invoice's.
function describeRepeatProblem(options: InvoiceOptions, payerQuantity: number | null): string {
  if (!options.repeatInterval) return ""
  if (payerQuantity !== null && payerQuantity > 1) return "A repeating invoice has one payer. Set How many payers to 1."
  if (options.underpaidOpenUntilLocal) return "Top-ups open until is for one-off invoices. Clear it to repeat."
  if (options.orderId.trim().length > 100) return "With Repeat, the order id is at most 100 characters."
  return ""
}

function isWebPageUrl(urlText: string): boolean {
  return URL.canParse(urlText) && /^https?:$/.test(new URL(urlText).protocol)
}

// Checks every option at once, so each wrong one gets its own message.
export function checkInvoiceOptions(options: InvoiceOptions): {
  fieldErrors: InvoiceOptionFieldErrors
  checkedOptions: CheckedInvoiceOptions | null
} {
  const fieldErrors: InvoiceOptionFieldErrors = {}
  const payerQuantity = readPayerQuantity(options.payerQuantityText)
  const payerQuantityProblem = describePayerQuantityProblem(options, payerQuantity)
  if (payerQuantityProblem) fieldErrors.payerQuantity = payerQuantityProblem
  const repeatProblem = describeRepeatProblem(options, payerQuantity)
  if (repeatProblem) fieldErrors.repeatInterval = repeatProblem
  const lifetimeMinutesIsNetworkDefault = options.lifetimeMinutesText.trim() === "" && !options.lifetimeMinutesTextIsUnreadable
  const lifetimeMinutes = Number(options.lifetimeMinutesText)
  if (!lifetimeMinutesIsNetworkDefault && (!Number.isInteger(lifetimeMinutes) || lifetimeMinutes < minimumLifetimeMinutes || lifetimeMinutes > maximumLifetimeMinutes)) {
    fieldErrors.lifetimeMinutes = `Pick a time, type whole minutes from ${minimumLifetimeMinutes} to ${maximumLifetimeMinutes} (12 hours), or leave it empty for the network default.`
  }
  const trimmedReturnUrl = options.returnUrl.trim()
  if (trimmedReturnUrl && !isWebPageUrl(trimmedReturnUrl)) fieldErrors.returnUrl = "That isn't a full link: start it with https://"
  const underpaidOpenUntil = options.underpaidOpenUntilLocal ? new Date(options.underpaidOpenUntilLocal) : null
  // The API reads years up to 9999; a longer one is no date at all to `Date`.
  if (underpaidOpenUntil && !(underpaidOpenUntil.getTime() < Date.UTC(10000, 0, 1))) {
    fieldErrors.underpaidOpenUntil = "That date is too far away. Check the year."
  }
  const underpaymentTolerancePercentProblem = describeUnderpaymentTolerancePercentProblem(options.underpaymentTolerancePercentText)
  if (underpaymentTolerancePercentProblem) fieldErrors.underpaymentTolerancePercent = underpaymentTolerancePercentProblem
  let metadata: unknown = undefined
  if (options.metadataText.trim()) {
    try {
      metadata = JSON.parse(options.metadataText)
      if (metadata === null || typeof metadata !== "object" || Array.isArray(metadata)) {
        fieldErrors.metadata = 'This must be a JSON object, like {"customer": "acme"}.'
      }
    } catch (parseError) {
      fieldErrors.metadata = `That isn't valid JSON: ${(parseError as Error).message}`
    }
  }
  if (Object.keys(fieldErrors).length > 0 || payerQuantity === null) return { fieldErrors, checkedOptions: null }
  return {
    fieldErrors,
    checkedOptions: {
      payerQuantity,
      repeatInterval: options.repeatInterval || undefined,
      lifetimeSeconds: lifetimeMinutesIsNetworkDefault ? undefined : lifetimeMinutes * 60,
      underpaymentTolerancePercent: normalizeUnderpaymentTolerancePercentText(options.underpaymentTolerancePercentText) || undefined,
      underpaidOpenUntil: underpaidOpenUntil?.toISOString(),
      returnUrl: trimmedReturnUrl || undefined,
      orderId: options.orderId.trim() || undefined,
      metadata,
      allowContractDestination: options.allowContractDestination || undefined,
    },
  }
}

// The changed options in a few words ("EUR", "15 min", "2 payers"), for the Options button on `/`.
export function summarizeChangedInvoiceOptions(options: InvoiceOptions): string[] {
  const changedOptionWords: string[] = []
  if (options.currencyCode !== defaultInvoiceOptions.currencyCode) changedOptionWords.push(options.currencyCode)
  if (options.lifetimeMinutesText.trim() !== defaultInvoiceOptions.lifetimeMinutesText && !options.lifetimeMinutesTextIsUnreadable) {
    const lifetimePreset = lifetimePresets.find((preset) => preset.minutes === options.lifetimeMinutesText)
    changedOptionWords.push(lifetimePreset?.label ?? `${options.lifetimeMinutesText.trim()} min`)
  }
  const payerQuantity = readPayerQuantity(options.payerQuantityText)
  if (payerQuantity !== 1) changedOptionWords.push(`${options.payerQuantityText.trim()} payers`)
  const repeatChoice = repeatIntervalChoices.find((choice) => choice.value === options.repeatInterval)
  if (options.repeatInterval && repeatChoice) changedOptionWords.push(repeatChoice.label.toLowerCase())
  if (options.returnUrl.trim()) changedOptionWords.push("return link")
  if (options.underpaidOpenUntilLocal) changedOptionWords.push("top-ups deadline")
  if (options.underpaymentTolerancePercentText.trim() !== defaultInvoiceOptions.underpaymentTolerancePercentText) {
    changedOptionWords.push(`${options.underpaymentTolerancePercentText.trim()}% shortfall`)
  }
  if (options.orderId.trim()) changedOptionWords.push("order id")
  if (options.metadataText.trim()) changedOptionWords.push("metadata")
  if (options.allowContractDestination) changedOptionWords.push("contract wallet")
  return changedOptionWords
}

// An accepted-shortfall field's text as the API reads it. The field is a text field (`inputMode="decimal"`), not
// `type="number"`: a number field the browser cannot parse ("0,5" where the browser's locale writes a dot) reads as
// "", which would quietly mean "the network's default". A shortfall is at most 5 with two decimals, so it has no digit
// grouping, and one "," is its decimal comma.
export function normalizeUnderpaymentTolerancePercentText(percentText: string): string {
  return percentText.trim().replace(",", ".")
}

// The sentence under the field, "" for a text the API takes; an empty one means the default.
export function describeUnderpaymentTolerancePercentProblem(percentText: string): string {
  const normalizedText = normalizeUnderpaymentTolerancePercentText(percentText)
  if (!normalizedText || (/^\d+(\.\d{1,2})?$/.test(normalizedText) && Number(normalizedText) <= 5)) return ""
  return "From 0 to 5, at most 2 decimals, or empty for the default."
}

// How the amount on `/` reads in its currency (invoice_options.ts has the currency): "$" or "€" before it with two
// decimals and the $1/$2/$5/$10 chips, or the coin's symbol after it with that coin's decimals (18 at most) and no
// chips; and the sentence for anything typed beyond them.
const quickFiatAmounts = ["1", "2", "5", "10"]
const fiatSignByCurrencyCode: Record<string, string> = { USD: "$", EUR: "€" }
const fiatSpokenNameByCurrencyCode: Record<string, string> = { USD: "US dollars", EUR: "euros" }
const fiatCutMessageByCurrencyCode: Record<string, string> = {
  USD: "Dollars and cents only, up to 999,999,999.99.",
  EUR: "Euros and cents only, up to 999,999,999.99.",
}

export interface AmountUnit {
  sign: string | null
  symbol: string | null
  fractionDigits: number
  spokenName: string
  cutMessage: string
  quickAmounts: string[]
}

export function describeAmountUnit(currencyCode: string, chainAssets: ChainAsset[] | null): AmountUnit {
  const fiatSign = fiatSignByCurrencyCode[currencyCode]
  if (fiatSign) {
    return {
      sign: fiatSign,
      symbol: null,
      fractionDigits: 2,
      spokenName: fiatSpokenNameByCurrencyCode[currencyCode],
      cutMessage: fiatCutMessageByCurrencyCode[currencyCode],
      quickAmounts: quickFiatAmounts,
    }
  }
  // The same symbol on two networks may count in different decimals: the fewest keeps the amount valid on both.
  const coinDecimalCounts = (chainAssets ?? []).filter((asset) => asset.symbol === currencyCode).map((asset) => asset.decimals)
  const coinDecimals = Math.min(...coinDecimalCounts, 18)
  return {
    sign: null,
    symbol: currencyCode,
    fractionDigits: coinDecimals,
    spokenName: currencyCode,
    cutMessage: `Up to 999,999,999 ${currencyCode}, with at most ${coinDecimals} decimals.`,
    quickAmounts: [],
  }
}
