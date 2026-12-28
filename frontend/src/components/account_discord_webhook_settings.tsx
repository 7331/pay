// `/settings`' "Discord" row and its sheet: a channel webhook that gets a short line for every invoice event. The API
// never sends its URL back, since the token in it posts to the channel, so the page shows the webhook's id. Once
// Discord says the webhook was deleted, sending stops and this says so.
import { Send } from "lucide-react"
import { useCallback, useEffect, useState } from "react"
import { toast } from "sonner"

import { AccountSettingsRow } from "@/components/account_settings_row"
import { DiscordWebhookUrlForm } from "@/components/discord_webhook_url_form"
import { OperatorAlertRepeatField } from "@/components/operator_alert_repeat_field"
import { ResponsiveSheet } from "@/components/responsive_sheet"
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
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, fetchApiJson, sessionHasEnded } from "@/lib/api_client"
import type { AccountDiscordWebhook, AccountWebhookDelivery, AccountWebhookFailureReason } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { describePasskeyError, passkeysAreSupported } from "@/lib/passkey_access"
import { formatShortTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"

// While the last message is queued or retrying soon, the state rereads itself this often.
const pendingMessageRefreshMilliseconds = 4000

// `http_status` reads as the answer's status.
const messageFailureDescriptions: Partial<Record<AccountWebhookFailureReason, string>> = {
  timeout: "Discord didn't answer in 15 s",
  connection_failed: "couldn't reach Discord",
  unresolvable_host: "couldn't reach Discord",
  address_not_public: "couldn't reach Discord",
  no_webhook: "the webhook was removed",
  rate_limited: "Discord asked to wait",
  discord_webhook_deleted: "the webhook is gone in Discord",
  discord_message_invalid: "Discord rejected the message",
  discord_thread_required: "this is a forum channel, so set the URL with ?thread_id= of a post",
}

function describeLatestMessage(latestMessage: AccountWebhookDelivery): string {
  const timeText = formatShortTime(latestMessage.created_at)
  if (latestMessage.status === "delivered") return `Last message sent ${timeText}.`
  const reasonText = latestMessage.last_failure_reason
    ? latestMessage.last_failure_reason === "http_status"
      ? `Discord answered ${latestMessage.last_response_status}`
      : (messageFailureDescriptions[latestMessage.last_failure_reason] ?? latestMessage.last_failure_reason)
    : ""
  if (latestMessage.status === "failed") return `Last message (${timeText}) didn't go out: ${reasonText || "it gave up"}.`
  if (!latestMessage.attempt_count) return `Last message (${timeText}) is on its way.`
  const nextText = latestMessage.next_attempt_at ? `, trying again ${formatShortTime(latestMessage.next_attempt_at)}` : ""
  return `Last message (${timeText}) not sent yet: ${reasonText || "retrying"}${nextText}.`
}

export function AccountDiscordWebhookSettings() {
  const { refreshAccountSession } = useAccountSession()
  const [discordWebhook, setDiscordWebhook] = useState<AccountDiscordWebhook | null>(null)
  const [loadError, setLoadError] = useState("")
  const [sheetIsOpen, setSheetIsOpen] = useState(false)
  // The sheet shows the URL field instead of the webhook.
  const [showsUrlForm, setShowsUrlForm] = useState(false)
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)
  const [isSendingTest, setIsSendingTest] = useState(false)

  // The state changes in the promise callbacks, once the API answers, never synchronously in the effects below.
  const reloadDiscordWebhook = useCallback(
    () =>
      fetchApiJson<AccountDiscordWebhook>("/api/v1/account/discord-webhook").then(
        (loadedDiscordWebhook) => {
          setDiscordWebhook(loadedDiscordWebhook)
          setLoadError("")
        },
        (loadFailure: unknown) => setLoadError(describeError(loadFailure)),
      ),
    [],
  )

  useEffect(() => {
    void reloadDiscordWebhook()
  }, [reloadDiscordWebhook])

  const latestMessageIsPending = discordWebhook?.latest_message?.status === "pending"
  useEffect(() => {
    if (!latestMessageIsPending) return
    const refreshTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") void reloadDiscordWebhook()
    }, pendingMessageRefreshMilliseconds)
    return () => window.clearInterval(refreshTimer)
  }, [latestMessageIsPending, reloadDiscordWebhook])

  async function handleActionFailure(actionFailure: unknown) {
    if (sessionHasEnded(actionFailure)) await refreshAccountSession()
    else toast.error(describePasskeyError(actionFailure))
  }

  async function sendTestMessage() {
    setIsSendingTest(true)
    try {
      await fetchApiJson<AccountWebhookDelivery>("/api/v1/account/discord-webhook/test-messages", { method: "POST" })
      toast.success("Test message queued. Check your Discord channel.")
      await reloadDiscordWebhook()
    } catch (testFailure) {
      await handleActionFailure(testFailure)
    } finally {
      setIsSendingTest(false)
    }
  }

  async function removeDiscordWebhook() {
    try {
      await fetchApiJson<unknown>("/api/v1/account/discord-webhook", { method: "DELETE" })
      toast.success("Discord webhook removed.")
      await reloadDiscordWebhook()
    } catch (removeFailure) {
      await handleActionFailure(removeFailure)
    }
  }

  const discordWebhookId = discordWebhook?.discord_webhook_id ?? null
  const isDeletedInDiscord = discordWebhook?.status === "deleted_in_discord"
  return (
    <>
      <AccountSettingsRow
        id="settings_discord_row"
        title="Discord"
        valueText={loadError ? "Can't load" : discordWebhook === null ? "…" : isDeletedInDiscord ? "Gone in Discord" : (discordWebhookId ?? "Off")}
        valueIsMonospace={Boolean(discordWebhookId) && !isDeletedInDiscord && !loadError}
        valueTone={loadError || isDeletedInDiscord ? "problem" : "default"}
        onOpen={() => setSheetIsOpen(true)}
      />
      <ResponsiveSheet
        isOpen={sheetIsOpen}
        onOpenChange={(nextIsOpen) => {
          if (passkeyPromptIsOpen) return
          setSheetIsOpen(nextIsOpen)
          if (!nextIsOpen) setShowsUrlForm(false)
        }}
        title={showsUrlForm ? (discordWebhookId ? "Change Discord webhook" : "Set a Discord webhook") : "Discord"}
        description={showsUrlForm ? "In Discord: channel settings, Integrations, Webhooks, Copy Webhook URL. A forum channel's URL needs ?thread_id= and a post's id." : undefined}
        testId="settings_discord_sheet"
      >
        {showsUrlForm ? (
          <DiscordWebhookUrlForm
            onPasskeyPromptChange={setPasskeyPromptIsOpen}
            onBack={() => setShowsUrlForm(false)}
            onSaved={(updatedDiscordWebhook) => {
              setDiscordWebhook(updatedDiscordWebhook)
              setShowsUrlForm(false)
              toast.success("Discord webhook set. Send a test message to check it.")
            }}
          />
        ) : loadError ? (
          <Alert id="settings_discord_webhook_message" variant="destructive">
            <AlertDescription>Can't load your Discord webhook: {loadError}</AlertDescription>
          </Alert>
        ) : discordWebhook === null ? (
          <Skeleton className="h-16 w-full rounded-2xl" />
        ) : (
          <div className="flex flex-col gap-3">
            <div>
              <p
                id="settings_discord_webhook_state"
                className={cn("rounded-xl border px-3.5 py-3 text-[15px] break-all", !discordWebhookId && "text-muted-foreground")}
              >
                {discordWebhookId
                  ? `Webhook ${discordWebhookId}${discordWebhook.discord_thread_id ? `, thread ${discordWebhook.discord_thread_id}` : ""}`
                  : "No Discord channel yet"}
              </p>
              {discordWebhook.latest_message && !isDeletedInDiscord ? (
                <p id="settings_discord_latest_message" className="mt-2 px-1 text-sm text-muted-foreground">
                  {describeLatestMessage(discordWebhook.latest_message)}
                </p>
              ) : null}
            </div>
            {discordWebhook.operator_alert_repeat_hours !== null && !isDeletedInDiscord ? (
              <OperatorAlertRepeatField
                repeatHours={discordWebhook.operator_alert_repeat_hours}
                onSaved={setDiscordWebhook}
                onActionFailure={handleActionFailure}
              />
            ) : null}
            {isDeletedInDiscord ? (
              <Alert id="settings_discord_webhook_deleted" variant="destructive">
                <AlertDescription>
                  Discord says this webhook (or its thread) is gone, so messages stopped
                  {discordWebhook.deleted_in_discord_at ? ` (${formatShortTime(discordWebhook.deleted_in_discord_at)})` : ""}. Make a
                  new one in Discord and set it here.
                </AlertDescription>
              </Alert>
            ) : null}
            <div className="flex flex-wrap gap-2">
              {passkeysAreSupported() ? (
                <Button
                  id="settings_set_discord_webhook_button"
                  type="button"
                  variant="secondary"
                  className={touchTargetButtonClassName}
                  onClick={() => setShowsUrlForm(true)}
                >
                  {discordWebhookId ? "Change" : "Set"}
                </Button>
              ) : null}
              {discordWebhookId && !isDeletedInDiscord ? (
                <Button
                  id="settings_send_test_discord_message_button"
                  type="button"
                  variant="secondary"
                  className={touchTargetButtonClassName}
                  disabled={isSendingTest}
                  onClick={() => void sendTestMessage()}
                >
                  {isSendingTest ? <Spinner /> : <Send />}
                  Send test message
                </Button>
              ) : null}
              {discordWebhookId ? (
                <AlertDialog>
                  <AlertDialogTrigger asChild>
                    <Button id="settings_remove_discord_webhook_button" type="button" variant="ghost" className={touchTargetButtonClassName}>
                      Remove
                    </Button>
                  </AlertDialogTrigger>
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>Remove the Discord webhook?</AlertDialogTitle>
                      <AlertDialogDescription>
                        The channel gets no more messages, and ones not sent yet stop. The webhook stays in Discord until
                        you delete it there.
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    <AlertDialogFooter>
                      <AlertDialogCancel className={touchTargetButtonClassName}>Keep it</AlertDialogCancel>
                      <AlertDialogAction
                        id="settings_confirm_remove_discord_webhook_button"
                        variant="destructive"
                        className={touchTargetButtonClassName}
                        onClick={() => void removeDiscordWebhook()}
                      >
                        Remove
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              ) : null}
            </div>
          </div>
        )}
      </ResponsiveSheet>
    </>
  )
}
