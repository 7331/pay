// Errors of "Create link" on `/` that need more than one sentence per code. The open-link cap (429
// `too_many_open_invoices`) counts a network's unclosed links; a signed-out seller can't cancel one, so the copy says
// they close on their own and when, from the answer's Retry-After. Every other error reads through `describeError`.
import { describeError, findApiError } from "@/lib/api_client"
import { isMoneyCurrency } from "@/lib/invoice_price"

function formatWaitInMinutes(waitSeconds: number): string {
  const waitMinutes = Math.max(1, Math.ceil(waitSeconds / 60))
  if (waitMinutes < 60) return waitMinutes === 1 ? "about a minute" : `about ${waitMinutes} minutes`
  const waitHours = Math.round(waitMinutes / 60)
  return waitHours === 1 ? "about an hour" : `about ${waitHours} hours`
}

function formatClockTimeAfter(waitSeconds: number): string {
  return new Date(Date.now() + waitSeconds * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
}

export function describeInvoiceCreationError(
  createError: unknown,
  { amountText, currencyCode }: { amountText: string; currencyCode: string },
): string {
  const apiError = findApiError(createError)
  if (apiError?.code === "too_many_open_invoices") {
    const firstSentence = "Too many open links from your network right now."
    if (apiError.retryAfterSeconds === null) {
      return `${firstSentence} A link closes once it's paid or its time to pay runs out; try again after that.`
    }
    const waitSeconds = apiError.retryAfterSeconds
    return `${firstSentence} Unpaid links close on their own when their time to pay runs out: the next one in ${formatWaitInMinutes(waitSeconds)}, at ${formatClockTimeAfter(waitSeconds)}.`
  }
  if (apiError?.code === "amount_below_minimum") {
    return isMoneyCurrency(currencyCode)
      ? `Amount: the smallest invoice is 1.00 ${currencyCode}.`
      : `Amount: the smallest invoice is worth 1.00 USD; ${amountText} ${currencyCode} is worth less.`
  }
  if (apiError?.code === "amount_has_too_many_decimals" && isMoneyCurrency(currencyCode)) {
    return "Amount: at most 2 decimals for a fiat currency."
  }
  return describeError(createError)
}
