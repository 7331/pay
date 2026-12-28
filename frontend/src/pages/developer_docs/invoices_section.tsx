import {
  acceptPartialPaymentExample,
  cancelInvoiceExample,
  createShopInvoiceExample,
  findOrderExample,
  listCustomerInvoicesExample,
  replaceExpiredOrderExample,
} from "@/pages/developer_docs/developer_docs_examples"
import {
  cancelInvoiceResponse,
  createShopInvoiceResponse,
  findOrderResponse,
  listCustomerInvoicesResponse,
  replaceExpiredOrderResponse,
} from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationFold, DocumentationReference, DocumentationRequest, ReferenceEntry } from "@/pages/developer_docs/documentation_blocks"

export function InvoicesSection() {
  return (
    <>
      <p>Send your own <code>order_id</code>. If a request times out, send it again: the same ID never makes a second invoice.</p>
      <DocumentationRequest example={createShopInvoiceExample} response={createShopInvoiceResponse} />
      <div>
        <DocumentationFold title="Find an order’s invoice">
          <DocumentationRequest example={findOrderExample} response={findOrderResponse} />
        </DocumentationFold>
        <DocumentationFold title="List a customer’s paid invoices">
          <p>This works if your order IDs start with the customer, like <code>customer-77:order-1042</code>.</p>
          <DocumentationRequest example={listCustomerInvoicesExample} response={listCustomerInvoicesResponse} />
          <p>Without the SDK, send <code>next_cursor</code> back as <code>cursor</code> for the next page, until it is null. All lists work this way.</p>
        </DocumentationFold>
        <DocumentationFold title="Replace an expired invoice">
          <p>You get a new invoice with a new payment address. This only works if nothing was paid.</p>
          <DocumentationRequest example={replaceExpiredOrderExample} response={replaceExpiredOrderResponse} />
        </DocumentationFold>
        <DocumentationFold title="Cancel an unpaid invoice">
          <DocumentationRequest example={cancelInvoiceExample} response={cancelInvoiceResponse} />
        </DocumentationFold>
        <DocumentationFold title="Accept an underpaid invoice as paid">
          <DocumentationRequest example={acceptPartialPaymentExample} />
        </DocumentationFold>
        <DocumentationFold title="All fields">
          <DocumentationReference>
            <ReferenceEntry name="price">Required. An amount as text and a currency: USD, EUR or a coin. At least 1 USD or EUR.</ReferenceEntry>
            <ReferenceEntry name="order_id">Your ID for the order.</ReferenceEntry>
            <ReferenceEntry name="replace_expired">Replace the order’s expired invoice.</ReferenceEntry>
            <ReferenceEntry name="accepted_assets">The <a href="#networks">coins</a> your customer can pick. Default: the ones ticked in Settings, without Monero.</ReferenceEntry>
            <ReferenceEntry name="note">Text your customer sees.</ReferenceEntry>
            <ReferenceEntry name="metadata">Your own JSON. Your customer never sees it.</ReferenceEntry>
            <ReferenceEntry name="return_url">Where the back button goes.</ReferenceEntry>
            <ReferenceEntry name="success_url">Where to go after paying. Default: <code>return_url</code>.</ReferenceEntry>
            <ReferenceEntry name="callback_url">Also sends this invoice’s events here. You need a <a href="#webhooks">webhook</a> first.</ReferenceEntry>
            <ReferenceEntry name="lifetime_seconds">Time to pay, 300 to 43200. Default: your setting, or 30 minutes.</ReferenceEntry>
            <ReferenceEntry name="underpayment_tolerance_percent">How much can be missing, 0 to 5. Default: your setting, or 1.</ReferenceEntry>
            <ReferenceEntry name="underpaid_open_until">Last moment to pay the rest. Default: no limit.</ReferenceEntry>
            <ReferenceEntry name="destination_address">Where the money goes. Default: your payout address.</ReferenceEntry>
            <ReferenceEntry name="allow_contract_destination"><code>true</code> if that address is a contract, such as a Safe.</ReferenceEntry>
          </DocumentationReference>
        </DocumentationFold>
        <DocumentationFold title="Errors">
          <p>An error is a code: <code>{'{"detail": "invoice_not_found"}'}</code></p>
          <DocumentationReference>
            <ReferenceEntry name="400">The code says what’s wrong with the request.</ReferenceEntry>
            <ReferenceEntry name="401">Wrong or removed token.</ReferenceEntry>
            <ReferenceEntry name="404">You have nothing with that ID.</ReferenceEntry>
            <ReferenceEntry name="429">Too many requests or open invoices. Wait for <code>Retry-After</code>.</ReferenceEntry>
            <ReferenceEntry name="503">Something is down. Try again later.</ReferenceEntry>
          </DocumentationReference>
        </DocumentationFold>
      </div>
    </>
  )
}
