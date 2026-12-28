// `/settings`' "Webhook" row and its sheet: one URL the account's own server gets every invoice event at, signed per
// Standard Webhooks. Changing the URL or rotating the secret asks for a fresh passkey check; the `whsec_` secret shows
// once. "Send test event" queues a sample of the picked type, signed like a real one and marked `"is_test": true`.
import { RotateCw, Send } from "lucide-react"
import { type FormEvent, useEffect, useState } from "react"
import { toast } from "sonner"

import { AccountSettingsRow } from "@/components/account_settings_row"
import { AccountWebhookDeliveryList } from "@/components/account_webhook_delivery_list"
import { ConfirmDialog } from "@/components/confirm_dialog"
import { ErrorAlert } from "@/components/error_alert"
import { LoadState } from "@/components/load_state"
import { PasskeyConfirmButtons } from "@/components/passkey_confirm_buttons"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountResource } from "@/hooks/use_account_resource"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, fetchApiJson, findApiError } from "@/lib/api_client"
import type { AccountWebhook, AccountWebhookDelivery, ChangedAccountWebhook, WebhookTestEventType } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { describePasskeyError, passkeysAreSupported, rotateAccountWebhookSecretWithPasskey, setAccountWebhookWithPasskey } from "@/lib/passkey_access"
import { formatShortTime } from "@/lib/time_formatting"

// While a delivery is queued or retrying soon, the list rereads itself this often.
const pendingDeliveryRefreshMilliseconds = 4000

// The types "Send test event" offers: the plain test first, then every event an account's own invoice, schedule or
// customer address can send. No refund events, which only invoices paying the operator's own address get.
const testWebhookEventTypes: WebhookTestEventType[] = [
  "webhook.test",
  "invoice.payment_detected",
  "invoice.underpaid",
  "invoice.paid",
  "invoice.overpaid",
  "invoice.expired",
  "invoice.cancelled",
  "invoice.swept",
  "invoice.sweep_failed",
  "invoice.late_payment",
  "invoice.stray_payment",
  "schedule.invoice_created",
  "deposit_address.payment_received",
  "deposit_address.stray_payment",
  "deposit_address.swept",
  "deposit_address.sweep_failed",
]

// What the sheet shows: the webhook, the URL field, or the secret the API just answered (first set or rotation), which
// shows once and is gone with this step.
type WebhookSheetStep = { kind: "overview" } | { kind: "url" } | { kind: "secret"; shownSecret: string }

// The row's value: the host alone fits a phone row; the sheet shows the whole URL.
function describeWebhookHost(webhookUrl: string): string {
  try {
    return new URL(webhookUrl).host
  } catch {
    return webhookUrl
  }
}

export function AccountWebhookSettings() {
  const { refreshSessionIfEnded } = useAccountSession()
  const { resource: accountWebhook, loadError, reload: reloadAccountWebhook, setResource: setAccountWebhook } = useAccountResource<AccountWebhook>("/api/v1/account/webhook")
  const [sheetIsOpen, setSheetIsOpen] = useState(false)
  const [sheetStep, setSheetStep] = useState<WebhookSheetStep>({ kind: "overview" })
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)
  const [isSendingTest, setIsSendingTest] = useState(false)
  const [testEventType, setTestEventType] = useState<WebhookTestEventType>("webhook.test")

  const hasPendingDelivery = accountWebhook?.latest_deliveries.some((delivery) => delivery.status === "pending") ?? false
  useEffect(() => {
    if (!hasPendingDelivery) return
    const refreshTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") void reloadAccountWebhook()
    }, pendingDeliveryRefreshMilliseconds)
    return () => window.clearInterval(refreshTimer)
  }, [hasPendingDelivery, reloadAccountWebhook])

  function changeSheetOpenState(nextIsOpen: boolean) {
    if (passkeyPromptIsOpen) return
    setSheetIsOpen(nextIsOpen)
    if (!nextIsOpen) setSheetStep({ kind: "overview" })
  }

  async function handleActionFailure(actionFailure: unknown) {
    if (await refreshSessionIfEnded(actionFailure)) return
    toast.error(describePasskeyError(actionFailure))
  }

  // A first URL answers with its secret; a changed one keeps the secret the account's server already has.
  function showSavedWebhook(savedWebhook: ChangedAccountWebhook) {
    setAccountWebhook(savedWebhook)
    if (savedWebhook.secret) {
      setSheetStep({ kind: "secret", shownSecret: savedWebhook.secret })
      return
    }
    toast.success("Webhook URL changed. The secret stays the same.")
    setSheetStep({ kind: "overview" })
  }

  async function rotateSecret() {
    setPasskeyPromptIsOpen(true)
    try {
      const rotatedWebhook = await rotateAccountWebhookSecretWithPasskey()
      setAccountWebhook(rotatedWebhook)
      setSheetStep({ kind: "secret", shownSecret: rotatedWebhook.secret })
    } catch (rotateFailure) {
      await handleActionFailure(rotateFailure)
    } finally {
      setPasskeyPromptIsOpen(false)
    }
  }

  async function removeWebhook() {
    try {
      await fetchApiJson<unknown>("/api/v1/account/webhook", { method: "DELETE" })
      toast.success("Webhook removed.")
      await reloadAccountWebhook()
    } catch (removeFailure) {
      await handleActionFailure(removeFailure)
    }
  }

  async function sendTestEvent() {
    setIsSendingTest(true)
    try {
      await fetchApiJson<AccountWebhookDelivery>("/api/v1/account/webhook/test-events", {
        method: "POST",
        body: { event_type: testEventType },
      })
      toast.success(`Test ${testEventType} queued. It shows below once sent.`)
      await reloadAccountWebhook()
    } catch (testFailure) {
      await handleActionFailure(testFailure)
    } finally {
      setIsSendingTest(false)
    }
  }

  async function resendDelivery(delivery: AccountWebhookDelivery) {
    try {
      await fetchApiJson<AccountWebhookDelivery>(`/api/v1/account/webhook/deliveries/${delivery.id}/resend`, { method: "POST" })
      toast.success(`${delivery.event_type} queued again.`)
      await reloadAccountWebhook()
    } catch (resendFailure) {
      await handleActionFailure(resendFailure)
    }
  }

  const webhookUrl = accountWebhook?.url ?? null
  // Standard Webhooks: a 410 Gone means the receiver wants no more, so the API stopped sending until the URL is set again.
  const webhookDisabledAt = accountWebhook?.disabled_at ?? null
  const sheetTitles: Record<WebhookSheetStep["kind"], string> = {
    overview: "Webhook",
    url: webhookUrl ? "Change webhook URL" : "Set a webhook",
    secret: "Copy your signing secret",
  }
  const sheetDescriptions: Record<WebhookSheetStep["kind"], string | undefined> = {
    overview: undefined,
    url: webhookUrl ? "Events go to the new URL, signed with the same secret." : "The signing secret shows once, right after.",
    secret: "This is the only time it shows. Your server checks each webhook's signature with it.",
  }
  let rowValueText: string | undefined
  if (webhookDisabledAt) rowValueText = "Stopped"
  else if (accountWebhook) rowValueText = webhookUrl ? describeWebhookHost(webhookUrl) : "Off"
  return (
    <>
      <AccountSettingsRow
        id="settings_webhook_row"
        title="Webhook"
        valueText={rowValueText}
        valueIsMonospace={Boolean(webhookUrl) && !webhookDisabledAt}
        valueIsProblem={webhookDisabledAt !== null}
        loadError={loadError}
        onOpen={() => setSheetIsOpen(true)}
      />
      <ResponsiveSheet
        isOpen={sheetIsOpen}
        onOpenChange={changeSheetOpenState}
        title={sheetTitles[sheetStep.kind]}
        description={sheetDescriptions[sheetStep.kind]}
        testId="settings_webhook_sheet"
      >
        {sheetStep.kind === "secret" ? (
          <div className="flex flex-col">
            <TapToCopyButton
              id="settings_webhook_secret"
              textToCopy={sheetStep.shownSecret}
              accessibleLabel="Copy the webhook signing secret"
              className="rounded-xl border px-3.5 py-3 text-left font-mono text-[15px] break-all"
            >
              {sheetStep.shownSecret}
            </TapToCopyButton>
            <Button
              id="settings_webhook_secret_done_button"
              type="button"
              className={cn(primaryActionButtonClassName, "mt-8 w-full")}
              onClick={() => setSheetStep({ kind: "overview" })}
            >
              Done
            </Button>
          </div>
        ) : sheetStep.kind === "url" ? (
          <AccountWebhookURLForm
            currentWebhookUrl={webhookUrl}
            passkeyPromptIsOpen={passkeyPromptIsOpen}
            onPasskeyPromptChange={setPasskeyPromptIsOpen}
            onBack={() => setSheetStep({ kind: "overview" })}
            onSaved={showSavedWebhook}
          />
        ) : (
          <div className="flex flex-col gap-3">
            <LoadState
              name="your webhook"
              loadError={loadError}
              neverLoaded={accountWebhook === null}
              skeleton={<Skeleton className="h-16 w-full rounded-2xl" />}
              onRetry={() => void reloadAccountWebhook()}
            />
            {accountWebhook ? (
              <>
                <p id="settings_webhook_url" className={cn("rounded-xl border px-3.5 py-3 font-mono text-[15px] break-all", !webhookUrl && "text-muted-foreground")}>
                  {webhookUrl ?? "No webhook yet"}
                </p>
                {webhookDisabledAt ? (
                  <ErrorAlert id="settings_webhook_disabled">
                    Your server answered 410 Gone, so events stopped ({formatShortTime(webhookDisabledAt)}). Set the URL again to
                    turn it back on.
                  </ErrorAlert>
                ) : null}
                <div className="flex flex-wrap gap-2">
                  {passkeysAreSupported() ? (
                    <Button id="settings_set_webhook_button" type="button" variant="secondary" className={touchTargetButtonClassName} onClick={() => setSheetStep({ kind: "url" })}>
                      {webhookUrl ? "Change URL" : "Set URL"}
                    </Button>
                  ) : null}
                  {webhookUrl ? (
                    <>
                      <ConfirmDialog
                        trigger={
                          <Button
                            id="settings_rotate_webhook_secret_button"
                            type="button"
                            variant="secondary"
                            className={touchTargetButtonClassName}
                            disabled={passkeyPromptIsOpen || !passkeysAreSupported()}
                          >
                            {passkeyPromptIsOpen ? <Spinner /> : <RotateCw />}
                            New secret
                          </Button>
                        }
                        title="Make a new signing secret?"
                        description="The old one stops signing at once, so update your server right after. It asks for your passkey."
                        confirmContent="Make a new one"
                        confirmVariant="default"
                        confirmButtonId="settings_confirm_rotate_webhook_secret_button"
                        onConfirm={() => void rotateSecret()}
                      />
                      <ConfirmDialog
                        trigger={
                          <Button id="settings_remove_webhook_button" type="button" variant="ghost" className={touchTargetButtonClassName}>
                            Remove
                          </Button>
                        }
                        title="Remove the webhook?"
                        description="Your server gets no more events, and deliveries not sent yet stop. Setting one again makes a new secret."
                        confirmContent="Remove"
                        confirmButtonId="settings_confirm_remove_webhook_button"
                        onConfirm={() => void removeWebhook()}
                      />
                    </>
                  ) : null}
                </div>
                {webhookUrl ? (
                  <div className="flex min-w-0 gap-2">
                    <Select
                      value={testEventType}
                      onValueChange={(value) => {
                        const pickedEventType = testWebhookEventTypes.find((eventType) => eventType === value)
                        if (pickedEventType) setTestEventType(pickedEventType)
                      }}
                    >
                      <SelectTrigger
                        id="settings_test_webhook_event_type_select"
                        aria-label="Test event type"
                        className="h-11! min-w-0 flex-1 rounded-xl font-mono text-sm"
                        disabled={Boolean(webhookDisabledAt)}
                      >
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {testWebhookEventTypes.map((eventType) => (
                          <SelectItem key={eventType} value={eventType} className="min-h-11 font-mono text-sm">
                            {eventType}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <Button
                      id="settings_send_test_webhook_button"
                      type="button"
                      variant="secondary"
                      className={cn(touchTargetButtonClassName, "shrink-0")}
                      disabled={isSendingTest || Boolean(webhookDisabledAt)}
                      onClick={() => void sendTestEvent()}
                    >
                      {isSendingTest ? <Spinner /> : <Send />}
                      Send test
                    </Button>
                  </div>
                ) : null}
                {accountWebhook.latest_deliveries.length > 0 ? (
                  <AccountWebhookDeliveryList
                    deliveries={accountWebhook.latest_deliveries}
                    canResend={webhookUrl !== null && webhookDisabledAt === null}
                    onReload={() => void reloadAccountWebhook()}
                    onResend={(delivery) => void resendDelivery(delivery)}
                  />
                ) : null}
              </>
            ) : null}
          </div>
        )}
      </ResponsiveSheet>
    </>
  )
}

// The webhook sheet's URL step: the URL, then a fresh passkey check of this account.
// The API takes only https:// from the public internet. A page served over http is a local stack, whose webhook receiver
// is on http too.
const webhookUrlProtocols = new Set(["https:", window.location.protocol])

const maximumWebhookUrlLength = 2048

function AccountWebhookURLForm({
  currentWebhookUrl,
  passkeyPromptIsOpen,
  onPasskeyPromptChange,
  onBack,
  onSaved,
}: {
  currentWebhookUrl: string | null
  passkeyPromptIsOpen: boolean
  onPasskeyPromptChange(passkeyPromptIsOpen: boolean): void
  onBack(): void
  onSaved(updatedWebhook: ChangedAccountWebhook): void
}) {
  const { refreshSessionIfEnded } = useAccountSession()
  const [webhookUrlText, setWebhookUrlText] = useState(currentWebhookUrl ?? "")
  const [webhookUrlError, setWebhookUrlError] = useState("")
  const [saveError, setSaveError] = useState("")

  async function confirmWithPasskey(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    setSaveError("")
    const trimmedUrl = webhookUrlText.trim()
    let nextUrlError = ""
    try {
      if (!trimmedUrl) nextUrlError = "Paste your server's webhook URL."
      else if (trimmedUrl.length > maximumWebhookUrlLength) nextUrlError = `That URL is too long: at most ${maximumWebhookUrlLength} characters.`
      else if (!webhookUrlProtocols.has(new URL(trimmedUrl).protocol)) nextUrlError = "Use an https:// URL."
    } catch {
      nextUrlError = "That's not a URL. It starts with https://."
    }
    setWebhookUrlError(nextUrlError)
    if (nextUrlError) return
    onPasskeyPromptChange(true)
    try {
      onSaved(await setAccountWebhookWithPasskey(trimmedUrl))
    } catch (saveFailure) {
      if (await refreshSessionIfEnded(saveFailure)) return
      const apiError = findApiError(saveFailure)
      if (apiError?.field === "url" || apiError?.code === "webhook_url_invalid" || apiError?.code === "webhook_url_not_public")
        setWebhookUrlError(describeError(saveFailure))
      else setSaveError(describePasskeyError(saveFailure))
    } finally {
      onPasskeyPromptChange(false)
    }
  }

  return (
    <form onSubmit={(submitEvent) => void confirmWithPasskey(submitEvent)} noValidate className="flex flex-col">
      <Field data-invalid={Boolean(webhookUrlError) || undefined}>
        <FieldLabel htmlFor="settings_webhook_url_input">URL</FieldLabel>
        <Input
          id="settings_webhook_url_input"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="off"
          placeholder="e.g. https://yourshop.com/webhooks/pay"
          value={webhookUrlText}
          aria-invalid={Boolean(webhookUrlError)}
          onChange={(changeEvent) => {
            setWebhookUrlText(changeEvent.target.value)
            setWebhookUrlError("")
            setSaveError("")
          }}
          className="h-12 rounded-xl px-3.5 font-mono text-base"
        />
        <FieldError id="settings_webhook_url_error">{webhookUrlError}</FieldError>
      </Field>
      <ErrorAlert id="settings_webhook_change_message" className="mt-4">{saveError}</ErrorAlert>
      <PasskeyConfirmButtons confirmButtonId="settings_confirm_webhook_button" passkeyPromptIsOpen={passkeyPromptIsOpen} onBack={onBack} />
    </form>
  )
}
