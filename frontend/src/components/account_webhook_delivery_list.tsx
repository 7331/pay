// The webhook sheet's newest deliveries (account_webhook_settings.tsx), each with its status, its attempts and Resend.
import { RefreshCw, Webhook } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { FieldLabel } from "@/components/ui/field"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item"
import type { AccountWebhookDelivery, AccountWebhookFailureReason } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { formatShortTime } from "@/lib/time_formatting"

// `http_status` reads as the answer's status; a Discord message's own reasons never reach this list.
const failureReasonDescriptions: Partial<Record<AccountWebhookFailureReason, string>> = {
  timeout: "no answer in 15 s",
  connection_failed: "couldn't connect",
  unresolvable_host: "the host name doesn't resolve",
  address_not_public: "the host isn't on the public internet",
  no_webhook: "the webhook was removed",
  receiver_gone: "your server answered 410 Gone",
}

function describeDeliveryStatus(delivery: AccountWebhookDelivery): { label: string; variant: "secondary" | "destructive" | "outline" } {
  if (delivery.status === "delivered") return { label: "Delivered", variant: "secondary" }
  if (delivery.status === "failed") return { label: "Failed", variant: "destructive" }
  return { label: delivery.attempt_count ? "Retrying" : "Queued", variant: "outline" }
}

function describeDeliveryAttempt(delivery: AccountWebhookDelivery): string {
  const attemptsText = `${delivery.attempt_count} ${delivery.attempt_count === 1 ? "attempt" : "attempts"}`
  const lastAnswerText = delivery.last_failure_reason
    ? delivery.last_failure_reason === "http_status"
      ? `answered ${delivery.last_response_status}`
      : (failureReasonDescriptions[delivery.last_failure_reason] ?? delivery.last_failure_reason)
    : delivery.last_response_status
      ? `answered ${delivery.last_response_status}`
      : ""
  const nextText = delivery.status === "pending" && delivery.next_attempt_at && delivery.attempt_count ? `, next ${formatShortTime(delivery.next_attempt_at)}` : ""
  return [attemptsText, lastAnswerText].filter(Boolean).join(", ") + nextText
}

export function AccountWebhookDeliveryList({
  deliveries,
  canResend,
  onReload,
  onResend,
}: {
  deliveries: AccountWebhookDelivery[]
  canResend: boolean
  onReload(): void
  onResend(delivery: AccountWebhookDelivery): void
}) {
  return (
    <ItemGroup className="gap-2" id="settings_webhook_delivery_list">
      <div className="flex items-center justify-between gap-3">
        <FieldLabel>Last deliveries</FieldLabel>
        <Button type="button" variant="ghost" className={touchTargetButtonClassName} aria-label="Reload the deliveries" onClick={onReload}>
          <RefreshCw />
        </Button>
      </div>
      {deliveries.map((delivery) => {
        const deliveryStatus = describeDeliveryStatus(delivery)
        return (
          <Item key={delivery.id} variant="outline" className="min-h-14 rounded-2xl" data-testid="settings_webhook_delivery_row">
            <ItemMedia variant="icon">
              <Webhook />
            </ItemMedia>
            <ItemContent className="min-w-0">
              <ItemTitle className="flex-wrap">
                <span className="font-mono text-sm break-all">{delivery.event_type}</span>
                <Badge variant={deliveryStatus.variant} data-testid="settings_webhook_delivery_status">
                  {deliveryStatus.label}
                </Badge>
              </ItemTitle>
              <ItemDescription>
                {formatShortTime(delivery.created_at)}, {describeDeliveryAttempt(delivery)}
              </ItemDescription>
            </ItemContent>
            <ItemActions className="gap-0">
              <Button
                type="button"
                variant="ghost"
                className={touchTargetButtonClassName}
                data-testid="settings_resend_webhook_delivery_button"
                disabled={!canResend}
                onClick={() => onResend(delivery)}
              >
                Resend
              </Button>
            </ItemActions>
          </Item>
        )
      })}
    </ItemGroup>
  )
}
