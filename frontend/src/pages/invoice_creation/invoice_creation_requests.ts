// What "Create link" on `/` sends: one invoice (signed in or out), a quantity link, or a schedule.
import { fetchApiJson } from "@/lib/api_client"
import type { AccountInvoice, AccountPaymentLink, AccountSchedule, PublicInvoice } from "@/lib/api_types"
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
