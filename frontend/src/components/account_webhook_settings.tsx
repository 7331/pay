// `/settings`' "Webhook" row ("Off" or the URL's host) and its sheet (2026-10-12, rows 2026-10-14): one URL the
// account's own server gets every invoice event at, signed per Standard Webhooks. Setting or changing the URL and
// rotating the secret ask for a fresh passkey check; the `whsec_` secret shows once, as the sheet's next step.
// "Send test event" queues the picked type (2026-10-21): `webhook.test` (a message, the default) or a sample invoice in
// the state that invoice event leaves one in, signed like a real one and marked `"is_test": true`. The newest
// deliveries follow (account_webhook_delivery_list.tsx). Everything acts at once.
import { RotateCw, Send } from "lucide-react"
import { useCallback, useEffect, useState } from "react"
import { toast } from "sonner"

import { AccountSettingsRow } from "@/components/account_settings_row"
import { AccountWebhookDeliveryList } from "@/components/account_webhook_delivery_list"
import { AccountWebhookUrlForm } from "@/components/account_webhook_url_form"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, fetchApiJson, sessionHasEnded } from "@/lib/api_client"
import type { AccountWebhook, AccountWebhookDelivery, WebhookTestEventType } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import {
  describePasskeyError,
  passkeysAreSupported,
  rotateAccountWebhookSecretWithPasskey,
} from "@/lib/passkey_access"
import { formatShortTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"

// While a delivery is queued or retrying soon, the list rereads itself this often.
const pendingDeliveryRefreshMilliseconds = 4000

// The types "Send test event" offers, as `POST /api/v1/account/webhook/test-events` takes them: the plain test first,
// then every invoice event an account's EVM invoice can send (PLAN.md section 8), a schedule's new invoice (section
// 18) and every customer address event (PLAN.md section 17); no refund events, which only invoices paying the
// operator's own address get. Kept in step with the API's WebhookTestEventType (a 400 otherwise).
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

// What the sheet shows: the webhook, the URL field, or a secret the API just answered.
type WebhookSheetStep = "overview" | "url" | "secret"

// The row's value: the host alone fits a phone row; the sheet shows the whole URL.
function describeWebhookHost(webhookUrl: string): string {
  try {
    return new URL(webhookUrl).host
  } catch {
    return webhookUrl
  }
}

export function AccountWebhookSettings() {
  const { refreshAccountSession } = useAccountSession()
  const [accountWebhook, setAccountWebhook] = useState<AccountWebhook | null>(null)
  const [webhookLoadError, setWebhookLoadError] = useState("")
  const [sheetIsOpen, setSheetIsOpen] = useState(false)
  const [sheetStep, setSheetStep] = useState<WebhookSheetStep>("overview")
  // A secret the API just answered (first set or rotation): shown once, as the sheet's "secret" step.
  const [shownSecret, setShownSecret] = useState("")
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)
  const [isSendingTest, setIsSendingTest] = useState(false)
  const [testEventType, setTestEventType] = useState<WebhookTestEventType>("webhook.test")

  // The state changes in the promise callbacks, once the API answers, never synchronously in the effects below.
  const reloadAccountWebhook = useCallback(
    () =>
      fetchApiJson<AccountWebhook>("/api/v1/account/webhook").then(
        (loadedWebhook) => {
          setAccountWebhook(loadedWebhook)
          setWebhookLoadError("")
        },
        (loadFailure: unknown) => setWebhookLoadError(describeError(loadFailure)),
      ),
    [],
  )

  useEffect(() => {
    void reloadAccountWebhook()
  }, [reloadAccountWebhook])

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
    if (!nextIsOpen) {
      // The secret shows once: closing the sheet drops it.
      setSheetStep("overview")
      setShownSecret("")
    }
  }

  async function handleActionFailure(actionFailure: unknown) {
    if (sessionHasEnded(actionFailure)) await refreshAccountSession()
    else toast.error(describePasskeyError(actionFailure))
  }

  async function rotateSecret() {
    setPasskeyPromptIsOpen(true)
    try {
      const updatedWebhook = await rotateAccountWebhookSecretWithPasskey()
      setAccountWebhook(updatedWebhook)
      setShownSecret(updatedWebhook.secret ?? "")
      setSheetStep("secret")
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
  const sheetTitles: Record<WebhookSheetStep, string> = {
    overview: "Webhook",
    url: webhookUrl ? "Change webhook URL" : "Set a webhook",
    secret: "Copy your signing secret",
  }
  const sheetDescriptions: Record<WebhookSheetStep, string | undefined> = {
    overview: undefined,
    url: webhookUrl ? "Events go to the new URL, signed with the same secret." : "The signing secret shows once, right after.",
    secret: "This is the only time it shows. Your server checks each webhook's signature with it.",
  }
  return (
    <>
      <AccountSettingsRow
        id="settings_webhook_row"
        title="Webhook"
        valueText={webhookLoadError ? "Can't load" : accountWebhook === null ? "…" : webhookDisabledAt ? "Stopped" : webhookUrl ? describeWebhookHost(webhookUrl) : "Off"}
        valueIsMonospace={Boolean(webhookUrl) && !webhookDisabledAt && !webhookLoadError}
        valueTone={webhookLoadError || webhookDisabledAt ? "problem" : "default"}
        onOpen={() => setSheetIsOpen(true)}
      />
      <ResponsiveSheet
        isOpen={sheetIsOpen}
        onOpenChange={changeSheetOpenState}
        title={sheetTitles[sheetStep]}
        description={sheetDescriptions[sheetStep]}
        testId="settings_webhook_sheet"
      >
        {sheetStep === "secret" ? (
          <div className="flex flex-col">
            <TapToCopyButton
              id="settings_webhook_secret"
              textToCopy={shownSecret}
              accessibleLabel="Copy the webhook signing secret"
              className="rounded-xl border px-3.5 py-3 text-left font-mono text-[15px] break-all"
            >
              {shownSecret}
            </TapToCopyButton>
            <Button
              id="settings_webhook_secret_done_button"
              type="button"
              className={cn(primaryActionButtonClassName, "mt-8 w-full")}
              onClick={() => {
                setShownSecret("")
                setSheetStep("overview")
              }}
            >
              Done
            </Button>
          </div>
        ) : sheetStep === "url" ? (
          <AccountWebhookUrlForm
            currentWebhookUrl={webhookUrl}
            onPasskeyPromptChange={setPasskeyPromptIsOpen}
            onBack={() => setSheetStep("overview")}
            onSaved={(updatedWebhook) => {
              setAccountWebhook(updatedWebhook)
              if (updatedWebhook.secret) {
                setShownSecret(updatedWebhook.secret)
                setSheetStep("secret")
              } else {
                toast.success("Webhook URL changed. The secret stays the same.")
                setSheetStep("overview")
              }
            }}
          />
        ) : webhookLoadError ? (
          <Alert id="settings_webhook_message" variant="destructive">
            <AlertDescription>Can't load your webhook: {webhookLoadError}</AlertDescription>
          </Alert>
        ) : accountWebhook === null ? (
          <Skeleton className="h-16 w-full rounded-2xl" />
        ) : (
          <div className="flex flex-col gap-3">
            <p id="settings_webhook_url" className={cn("rounded-xl border px-3.5 py-3 font-mono text-[15px] break-all", !webhookUrl && "text-muted-foreground")}>
              {webhookUrl ?? "No webhook yet"}
            </p>
            {webhookDisabledAt ? (
              <Alert id="settings_webhook_disabled" variant="destructive">
                <AlertDescription>
                  Your server answered 410 Gone, so events stopped ({formatShortTime(webhookDisabledAt)}). Set the URL again
                  to turn it back on.
                </AlertDescription>
              </Alert>
            ) : null}
            <div className="flex flex-wrap gap-2">
              {passkeysAreSupported() ? (
                <Button id="settings_set_webhook_button" type="button" variant="secondary" className={touchTargetButtonClassName} onClick={() => setSheetStep("url")}>
                  {webhookUrl ? "Change URL" : "Set URL"}
                </Button>
              ) : null}
              {webhookUrl ? (
                <>
                  <AlertDialog>
                    <AlertDialogTrigger asChild>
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
                    </AlertDialogTrigger>
                    <AlertDialogContent>
                      <AlertDialogHeader>
                        <AlertDialogTitle>Make a new signing secret?</AlertDialogTitle>
                        <AlertDialogDescription>
                          The old one stops signing at once, so update your server right after. It asks for your passkey.
                        </AlertDialogDescription>
                      </AlertDialogHeader>
                      <AlertDialogFooter>
                        <AlertDialogCancel className={touchTargetButtonClassName}>Keep it</AlertDialogCancel>
                        <AlertDialogAction id="settings_confirm_rotate_webhook_secret_button" className={touchTargetButtonClassName} onClick={() => void rotateSecret()}>
                          Make a new one
                        </AlertDialogAction>
                      </AlertDialogFooter>
                    </AlertDialogContent>
                  </AlertDialog>
                  <AlertDialog>
                    <AlertDialogTrigger asChild>
                      <Button id="settings_remove_webhook_button" type="button" variant="ghost" className={touchTargetButtonClassName}>
                        Remove
                      </Button>
                    </AlertDialogTrigger>
                    <AlertDialogContent>
                      <AlertDialogHeader>
                        <AlertDialogTitle>Remove the webhook?</AlertDialogTitle>
                        <AlertDialogDescription>
                          Your server gets no more events, and deliveries not sent yet stop. Setting one again makes a new
                          secret.
                        </AlertDialogDescription>
                      </AlertDialogHeader>
                      <AlertDialogFooter>
                        <AlertDialogCancel className={touchTargetButtonClassName}>Keep it</AlertDialogCancel>
                        <AlertDialogAction
                          id="settings_confirm_remove_webhook_button"
                          variant="destructive"
                          className={touchTargetButtonClassName}
                          onClick={() => void removeWebhook()}
                        >
                          Remove
                        </AlertDialogAction>
                      </AlertDialogFooter>
                    </AlertDialogContent>
                  </AlertDialog>
                </>
              ) : null}
            </div>
            {webhookUrl ? (
              <div className="flex min-w-0 gap-2">
                <Select value={testEventType} onValueChange={(nextEventType) => setTestEventType(testWebhookEventTypes.find((eventType) => eventType === nextEventType) ?? "webhook.test")}>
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
          </div>
        )}
      </ResponsiveSheet>
    </>
  )
}
