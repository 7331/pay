// The answers the docs show: real ones, with made-up ids and addresses. The end-to-end runs record them and fail when
// the API's answers no longer have the same shape. The webhook events are the ones "Send test" sends.
import capturedResponses from "./developer_docs_responses.json"

export type DocumentationExampleResponse = {
  statusText: string
  body: string
}

function describeJsonResponse(statusText: string, responseJson: unknown): DocumentationExampleResponse {
  return { statusText, body: JSON.stringify(responseJson, null, 2) }
}

export const createInvoiceResponse = describeJsonResponse("201 Created", capturedResponses.create_invoice)
export const readInvoiceResponse = describeJsonResponse("200 OK", capturedResponses.read_invoice)
export const findOrderResponse = describeJsonResponse("200 OK", capturedResponses.find_order)
export const listCustomerInvoicesResponse = describeJsonResponse("200 OK", capturedResponses.list_customer_invoices)
export const listChainsResponse = describeJsonResponse("200 OK", capturedResponses.list_chains)
export const choosePaymentOptionResponse = describeJsonResponse("200 OK", capturedResponses.choose_payment_option)
export const listRatesResponse = describeJsonResponse("200 OK", capturedResponses.list_rates)
export const cancelInvoiceResponse = describeJsonResponse("200 OK", capturedResponses.cancel_invoice)
export const replaceExpiredOrderResponse = describeJsonResponse("201 Created", capturedResponses.replace_expired_order)
export const createShopInvoiceResponse = describeJsonResponse("201 Created", capturedResponses.shop_links_and_callback)
export const listEventsResponse = describeJsonResponse(
  "200 OK (first events)",
  capturedResponses.list_invoice_events,
)
export const createPaymentLinkResponse = describeJsonResponse("201 Created", capturedResponses.create_payment_link)
export const closePaymentLinkResponse = describeJsonResponse("200 OK", capturedResponses.close_payment_link)
export const createDepositAddressResponse = describeJsonResponse(
  "201 Created",
  capturedResponses.create_deposit_address,
)
export const readDepositAddressResponse = describeJsonResponse("200 OK", capturedResponses.read_deposit_address)
export const listDepositAddressesResponse = describeJsonResponse(
  "200 OK",
  capturedResponses.list_deposit_addresses,
)
export const createScheduleResponse = describeJsonResponse("201 Created", capturedResponses.create_schedule)
export const readScheduleResponse = describeJsonResponse("200 OK", capturedResponses.read_schedule)
export const listScheduleInvoicesResponse = describeJsonResponse("200 OK", capturedResponses.list_schedule_invoices)
export const pauseScheduleResponse = describeJsonResponse("200 OK", capturedResponses.pause_schedule)
export const resumeScheduleResponse = describeJsonResponse("200 OK", capturedResponses.resume_schedule)
export const cancelScheduleResponse = describeJsonResponse("200 OK", capturedResponses.cancel_schedule)
export const exportInvoicesResponse: DocumentationExampleResponse = {
  statusText: "200 OK, text/csv (first rows)",
  body: capturedResponses.invoice_export_csv.replaceAll("\r\n", "\n"),
}

export const webhookEventExamples = Object.entries(capturedResponses.webhook_events).map(([eventType, eventBody]) => ({
  eventType,
  body: JSON.stringify(eventBody, null, 2),
}))
