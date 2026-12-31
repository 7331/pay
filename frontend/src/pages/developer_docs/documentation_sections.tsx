import { useState } from "react"
import { Link } from "react-router"

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import {
  acceptPartialPaymentExample,
  cancelInvoiceExample,
  cancelScheduleExample,
  chooseCoinsExample,
  choosePaymentOptionExample,
  closePaymentLinkExample,
  createDepositAddressExample,
  createInvoiceExample,
  createPaymentLinkExample,
  createScheduleExample,
  createShopInvoiceExample,
  exportInvoicesExample,
  findOrderExample,
  installSdkExample,
  listChainsExample,
  listCustomerInvoicesExample,
  listDepositAddressesExample,
  listEventsExample,
  listPaymentLinkInvoicesExample,
  listPaymentLinksExample,
  listRatesExample,
  listScheduleInvoicesExample,
  listSchedulesExample,
  pauseScheduleExample,
  readDepositAddressExample,
  readInvoiceExample,
  readPaymentLinkExample,
  readScheduleExample,
  receiveWebhookExample,
  replaceExpiredOrderExample,
  resumeScheduleExample,
  runYourOwnExample,
  sourceCodeURL,
  useYourOwnServerExample,
  verifyWebhookExample,
} from "@/pages/developer_docs/developer_docs_examples"
import {
  cancelInvoiceResponse,
  cancelScheduleResponse,
  choosePaymentOptionResponse,
  closePaymentLinkResponse,
  createDepositAddressResponse,
  createInvoiceResponse,
  createPaymentLinkResponse,
  createScheduleResponse,
  createShopInvoiceResponse,
  exportInvoicesResponse,
  findOrderResponse,
  listChainsResponse,
  listCustomerInvoicesResponse,
  listDepositAddressesResponse,
  listEventsResponse,
  listRatesResponse,
  listScheduleInvoicesResponse,
  pauseScheduleResponse,
  readDepositAddressResponse,
  readInvoiceResponse,
  readScheduleResponse,
  replaceExpiredOrderResponse,
  resumeScheduleResponse,
  webhookEventExamples,
} from "@/pages/developer_docs/developer_docs_responses"
import {
  DocumentationCard,
  DocumentationCode,
  DocumentationCodeBlock,
  DocumentationFold,
  DocumentationReference,
  DocumentationRequest,
  ReferenceEntry,
} from "@/pages/developer_docs/documentation_blocks"

export function QuickstartSection() {
  return (
    <>
      <p>Set your payout address and make an API token in <Link to="/settings">Settings</Link>. Keep the token on your server.</p>
      <DocumentationCodeBlock title="Install the Python SDK" code={installSdkExample} />
      <h3>1. Create an invoice</h3>
      <DocumentationRequest example={createInvoiceExample} response={createInvoiceResponse} />
      <h3>2. Send your customer the <code>url</code></h3>
      <p>They pick a coin and pay there.</p>
      <h3>3. Check that it’s paid</h3>
      <DocumentationRequest example={readInvoiceExample} response={readInvoiceResponse} />
      <p>Without the SDK, check that <code>status</code> is <code>paid</code> or <code>overpaid</code>.</p>
    </>
  )
}

export function APIBasicsSection() {
  return (
    <>
      <p>The Python SDK handles all of this. In any other language, send JSON over HTTPS:</p>
      <DocumentationReference>
        <ReferenceEntry name="https://pay.7331.org/api/v1">Every path on this page comes after this address.</ReferenceEntry>
        <ReferenceEntry name="Authorization: Bearer pay_tok_...">Send your API token with every request.</ReferenceEntry>
        <ReferenceEntry name={'"amount": "5.00"'}>Amounts are text, never a JSON number, so no digit gets lost.</ReferenceEntry>
        <ReferenceEntry name="next_cursor">Lists come in pages. Send this back as <code>cursor</code> for the next one, until it is null.</ReferenceEntry>
      </DocumentationReference>
      <h3>Errors</h3>
      <p>An error is a code: <code>{'{"detail": "invoice_not_found"}'}</code></p>
      <DocumentationReference>
        <ReferenceEntry name="400">The code says what’s wrong with the request.</ReferenceEntry>
        <ReferenceEntry name="401">Wrong or removed token.</ReferenceEntry>
        <ReferenceEntry name="404">You have nothing with that ID.</ReferenceEntry>
        <ReferenceEntry name="429">Too many requests or open invoices. Wait for <code>Retry-After</code>.</ReferenceEntry>
        <ReferenceEntry name="503">Something is down. Try again later.</ReferenceEntry>
      </DocumentationReference>
    </>
  )
}

export function RunYourOwnSection() {
  return (
    <>
      <p>All the code is on <a href={sourceCodeURL}>GitHub</a>: the API, this website, the contracts, the Monero scanner and the SDK. You need Docker with Compose.</p>
      <DocumentationCodeBlock title="Start your own server" code={runYourOwnExample} />
      <p>It starts with no networks. The <a href={`${sourceCodeURL}#run-it`}>README</a> shows how to turn on the ones you want.</p>
      <p>Then point the SDK at it:</p>
      <DocumentationCodeBlock title="Use your own server" code={useYourOwnServerExample} />
    </>
  )
}

export function PaymentStatusSection() {
  return (
    <>
      <p>Fulfil on <code>paid</code> and <code>overpaid</code>. Never trust a redirect or a transaction hash.</p>
      <DocumentationReference>
        <ReferenceEntry name="awaiting_asset">No coin picked yet.</ReferenceEntry>
        <ReferenceEntry name="awaiting_payment">Waiting for the money.</ReferenceEntry>
        <ReferenceEntry name="confirming">Payment seen, not final yet. Seconds on Polygon, about 20 minutes on Arbitrum.</ReferenceEntry>
        <ReferenceEntry name="underpaid">Too little arrived. Your customer can send the rest.</ReferenceEntry>
        <ReferenceEntry name="paid">Done.</ReferenceEntry>
        <ReferenceEntry name="overpaid">Done, with more than you asked for.</ReferenceEntry>
        <ReferenceEntry name="expired">Nobody paid in time.</ReferenceEntry>
        <ReferenceEntry name="cancelled">You cancelled it.</ReferenceEntry>
      </DocumentationReference>
      <DocumentationFold title="Late money, extra money and wrong coins">
        <p>It all goes to your payout address, and any refund is up to you. Late money sets <code>has_late_payment</code>. Wrong coins are listed in <code>stray_payments</code>. Neither makes an invoice paid.</p>
      </DocumentationFold>
    </>
  )
}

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
      </div>
    </>
  )
}

export function QuantityLinksSection() {
  return (
    <>
      <p>One link for up to 1000 customers. Each gets their own invoice.</p>
      <DocumentationRequest example={createPaymentLinkExample} response={createPaymentLinkResponse} />
      <div>
        <DocumentationFold title="See how many paid">
          <DocumentationRequest example={readPaymentLinkExample} />
        </DocumentationFold>
        <DocumentationFold title="List a link’s invoices">
          <DocumentationRequest example={listPaymentLinkInvoicesExample} />
        </DocumentationFold>
        <DocumentationFold title="List your links">
          <DocumentationRequest example={listPaymentLinksExample} />
        </DocumentationFold>
        <DocumentationFold title="Close a link">
          <p>Invoices already made can still be paid.</p>
          <DocumentationRequest example={closePaymentLinkExample} response={closePaymentLinkResponse} />
        </DocumentationFold>
      </div>
    </>
  )
}

export function ScheduledInvoicesSection() {
  return (
    <>
      <p>Makes a new invoice every day, week or month. We never charge your customer: on each <code>schedule.invoice_created</code> <a href="#webhooks">event</a>, send them the invoice’s <code>url</code>.</p>
      <DocumentationRequest example={createScheduleExample} response={createScheduleResponse} />
      <div>
        <DocumentationFold title="All fields">
          <p>The same as an <a href="#invoices">invoice</a>, without <code>order_id</code>, <code>replace_expired</code> and <code>underpaid_open_until</code>, and without Monero. Customers get 12 hours to pay, unless you set <code>lifetime_seconds</code>. Plus:</p>
          <DocumentationReference>
            <ReferenceEntry name="interval">Required. <code>daily</code>, <code>weekly</code> or <code>monthly</code>.</ReferenceEntry>
            <ReferenceEntry name="starts_at">Default: now.</ReferenceEntry>
            <ReferenceEntry name="ends_after_invoice_count">Stop after this many invoices.</ReferenceEntry>
            <ReferenceEntry name="ends_at">Or stop at this time.</ReferenceEntry>
            <ReferenceEntry name="order_id_prefix">Each order ID is this plus the date, like <code>customer-77-premium-20261021</code>.</ReferenceEntry>
          </DocumentationReference>
        </DocumentationFold>
        <DocumentationFold title="Pause">
          <DocumentationRequest example={pauseScheduleExample} response={pauseScheduleResponse} />
        </DocumentationFold>
        <DocumentationFold title="Resume">
          <p>Dates missed while paused are not billed.</p>
          <DocumentationRequest example={resumeScheduleExample} response={resumeScheduleResponse} />
        </DocumentationFold>
        <DocumentationFold title="Cancel for good">
          <DocumentationRequest example={cancelScheduleExample} response={cancelScheduleResponse} />
        </DocumentationFold>
        <DocumentationFold title="Read a schedule">
          <p>If an invoice couldn’t be made, <code>last_failure_code</code> says why. We keep trying until the next date.</p>
          <DocumentationRequest example={readScheduleExample} response={readScheduleResponse} />
        </DocumentationFold>
        <DocumentationFold title="List a schedule’s invoices">
          <DocumentationRequest example={listScheduleInvoicesExample} response={listScheduleInvoicesResponse} />
        </DocumentationFold>
        <DocumentationFold title="List your schedules">
          <DocumentationRequest example={listSchedulesExample} />
        </DocumentationFold>
      </div>
    </>
  )
}

export function CustomerAddressesSection() {
  return (
    <>
      <p>A permanent address for one customer, for example to top up a balance. The same customer and network always get the same address.</p>
      <DocumentationRequest example={createDepositAddressExample} response={createDepositAddressResponse} />
      <p>Credit each payment once, by its <code>id</code>:</p>
      <DocumentationRequest example={readDepositAddressExample} response={readDepositAddressResponse} />
      <p>Or wait for the <code>deposit_address.payment_received</code> <a href="#webhooks">event</a>. Payments show up about a minute after they are final, or within 20 minutes on an address that hasn’t been used for a day.</p>
      <DocumentationFold title="List your customers’ addresses">
        <DocumentationRequest example={listDepositAddressesExample} response={listDepositAddressesResponse} />
      </DocumentationFold>
    </>
  )
}

export function NetworksSection() {
  return (
    <>
      <p>Choose the coins your customer can pay with:</p>
      <DocumentationRequest example={chooseCoinsExample} />
      <p>Monero (<code>monero</code>) can’t be mixed with other networks. Set your Monero wallet in Settings first.</p>
      <div>
        <DocumentationFold title="List all networks and coins">
          <DocumentationRequest example={listChainsExample} response={listChainsResponse} />
          <p>While a network’s <code>status</code> is <code>delayed</code>, payments on it take longer to show up.</p>
          <p>A network you turn off in Settings takes no new invoices. Asking for it answers <code>chain_turned_off</code>.</p>
        </DocumentationFold>
        <DocumentationFold title="Build your own payment page">
          <p>If the status is <code>awaiting_asset</code>, let your customer pick from <code>payment_options</code>, then send the pick. It can’t be changed.</p>
          <DocumentationRequest example={choosePaymentOptionExample} response={choosePaymentOptionResponse} />
          <p>Show <code>amount_due</code>, <code>deposit_address</code> and <code>expires_at</code> from the answer.</p>
          <p>If <code>is_network_off</code> is true, don’t ask for a payment: the server isn’t watching that network, and an open invoice has no <code>deposit_address</code> until it is back.</p>
        </DocumentationFold>
      </div>
    </>
  )
}

export function ExchangeRatesSection() {
  return (
    <>
      <p>Each coin’s price in USD and EUR, at most 40 seconds old. A price is null while we have none.</p>
      <DocumentationRequest example={listRatesExample} response={listRatesResponse} />
    </>
  )
}

export function CSVExportSection() {
  return (
    <>
      <p>One row per invoice, then one per payment, payout and refund. Times are UTC.</p>
      <DocumentationRequest example={exportInvoicesExample} response={exportInvoicesResponse} />
    </>
  )
}

// A list instead of tabs: the event types would not fit on a phone.
function WebhookEventExamples() {
  const [shownEventType, setShownEventType] = useState("invoice.paid")
  const shownEvent = webhookEventExamples.find((eventExample) => eventExample.eventType === shownEventType)
  if (!shownEvent) throw new Error(`The docs have no example of ${shownEventType}.`)
  return (
    <DocumentationCard title="Example body" textToCopy={shownEvent.body} copyLabel={`Copy the ${shownEventType} example`}>
      <div className="border-b p-2">
        <Select value={shownEventType} onValueChange={setShownEventType}>
          <SelectTrigger id="developer_docs_webhook_event_type_select" aria-label="Event type" className="h-11! w-full rounded-lg font-mono text-sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {webhookEventExamples.map(({ eventType }) => (
              <SelectItem key={eventType} value={eventType} className="min-h-11 font-mono text-sm">
                {eventType}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="max-h-[28rem] overflow-y-auto">
        <DocumentationCode label={`${shownEventType} example body`} code={shownEvent.body} />
      </div>
    </DocumentationCard>
  )
}

export function WebhooksSection() {
  return (
    <>
      <p>Set your server’s HTTPS address in <Link to="/settings">Settings</Link>, copy the <code>whsec_...</code> secret, and run this:</p>
      <DocumentationCodeBlock title="Receive webhooks" code={receiveWebhookExample} />
      <p>Try it with <strong>Send test</strong> in Settings. If your server doesn’t answer 2xx, we try again for about three days.</p>
      <div>
        <DocumentationFold title="Every event’s body">
          <WebhookEventExamples />
        </DocumentationFold>
        <DocumentationFold title="Check the signature without the SDK">
          <p>Any <a href="https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md">Standard Webhooks</a> library works too. Use the body exactly as it arrived.</p>
          <DocumentationCodeBlock title="Check it in plain Python" code={verifyWebhookExample} />
        </DocumentationFold>
        <DocumentationFold title="List events you missed">
          <DocumentationRequest example={listEventsExample} response={listEventsResponse} />
        </DocumentationFold>
      </div>
    </>
  )
}
