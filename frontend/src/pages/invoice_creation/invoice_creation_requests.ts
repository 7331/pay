// What "Create link" on `/` sends: one invoice (signed in or out), a quantity link, or a schedule.
import { describeError, fetchApiJson, findApiError } from "@/lib/api_client"
import type { AccountInvoice, AccountPaymentLink, AccountSchedule, PublicInvoice } from "@/lib/api_types"
import { isMoneyCurrency } from "@/lib/invoice_price"
import type { CheckedInvoiceOptions } from "@/pages/invoice_creation/invoice_options"

interface InvoiceRequest {
  amount: string
  currencyCode: string
  acceptedSymbolsByNetworkId: Record<string, string[]>
  // undefined on an XMR link: it pays the account's Monero wallet.
  receiverAddress: string | undefined
  noteText: string
}

// JSON.stringify drops the undefined fields.
function buildRequestBody(invoiceRequest: InvoiceRequest) {
  return {
    price: { amount: invoiceRequest.amount, currency: invoiceRequest.currencyCode },
    accepted_assets: invoiceRequest.acceptedSymbolsByNetworkId,
    destination_address: invoiceRequest.receiverAddress,
    note: invoiceRequest.noteText || undefined,
  }
}

function buildAccountRequestBody(invoiceRequest: InvoiceRequest, checkedOptions: CheckedInvoiceOptions) {
  return {
    ...buildRequestBody(invoiceRequest),
    allow_contract_destination: checkedOptions.allowContractDestination,
    lifetime_seconds: checkedOptions.lifetimeSeconds,
    underpayment_tolerance_percent: checkedOptions.underpaymentTolerancePercent,
    return_url: checkedOptions.returnUrl,
  }
}

export function createPublicInvoice(invoiceRequest: InvoiceRequest): Promise<PublicInvoice> {
  return fetchApiJson<PublicInvoice>("/api/v1/public/invoices", { method: "POST", body: buildRequestBody(invoiceRequest) })
}

export function createAccountInvoice(invoiceRequest: InvoiceRequest, checkedOptions: CheckedInvoiceOptions): Promise<AccountInvoice> {
  return fetchApiJson<AccountInvoice>("/api/v1/invoices", {
    method: "POST",
    body: {
      ...buildAccountRequestBody(invoiceRequest, checkedOptions),
      order_id: checkedOptions.orderId,
      underpaid_open_until: checkedOptions.underpaidOpenUntil,
      metadata: checkedOptions.metadata,
    },
  })
}

export function createPaymentLink(invoiceRequest: InvoiceRequest, checkedOptions: CheckedInvoiceOptions): Promise<AccountPaymentLink> {
  return fetchApiJson<AccountPaymentLink>("/api/v1/payment-links", {
    method: "POST",
    body: { ...buildAccountRequestBody(invoiceRequest, checkedOptions), quantity: checkedOptions.payerQuantity },
  })
}

// The watcher makes a schedule's first invoice within a minute; it goes to the account's webhook.
export function createSchedule(invoiceRequest: InvoiceRequest, checkedOptions: CheckedInvoiceOptions): Promise<AccountSchedule> {
  return fetchApiJson<AccountSchedule>("/api/v1/schedules", {
    method: "POST",
    body: {
      ...buildAccountRequestBody(invoiceRequest, checkedOptions),
      interval: checkedOptions.repeatInterval,
      order_id_prefix: checkedOptions.orderId,
      metadata: checkedOptions.metadata,
    },
  })
}

// Errors of "Create link" on `/` that need more than one sentence per code. The open-link cap (429
// `too_many_open_invoices`) counts a network's unclosed links; a signed-out seller can't cancel one, so the copy says
// they close on their own and when, from the answer's Retry-After. Every other error reads through `describeError`.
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
