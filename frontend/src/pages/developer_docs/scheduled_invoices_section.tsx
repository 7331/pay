import {
  cancelScheduleExample,
  createScheduleExample,
  listScheduleInvoicesExample,
  listSchedulesExample,
  pauseScheduleExample,
  readScheduleExample,
  resumeScheduleExample,
} from "@/pages/developer_docs/developer_docs_examples"
import {
  cancelScheduleResponse,
  createScheduleResponse,
  listScheduleInvoicesResponse,
  pauseScheduleResponse,
  readScheduleResponse,
  resumeScheduleResponse,
} from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationFold, DocumentationReference, DocumentationRequest, ReferenceEntry } from "@/pages/developer_docs/documentation_blocks"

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
