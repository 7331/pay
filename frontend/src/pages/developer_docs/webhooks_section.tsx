import { useState } from "react"
import { Link } from "react-router"

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { listEventsExample, receiveWebhookExample, verifyWebhookExample } from "@/pages/developer_docs/developer_docs_examples"
import { listEventsResponse, webhookEventExamples } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationCard, DocumentationCode, DocumentationCodeBlock, DocumentationFold, DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

// A list instead of tabs: the event types would not fit on a phone.
function WebhookEventExamples() {
  const [shownEventType, setShownEventType] = useState("invoice.paid")
  const shownEvent = webhookEventExamples.find((eventExample) => eventExample.eventType === shownEventType)
  if (!shownEvent) return null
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
