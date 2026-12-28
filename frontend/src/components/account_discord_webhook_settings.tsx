// `/settings`' "Discord" row and its sheet: a channel webhook that gets a short line for every invoice event. The API
// never sends its URL back, since the token in it posts to the channel, so the page shows the webhook's id. Once
// Discord says the webhook was deleted, sending stops and this says so.
import { Send } from "lucide-react"
import { type FormEvent, useEffect, useState } from "react"
import { toast } from "sonner"

import { AccountSettingsRow } from "@/components/account_settings_row"
import { ConfirmDialog } from "@/components/confirm_dialog"
import { ErrorAlert } from "@/components/error_alert"
import { LoadState } from "@/components/load_state"
import { PasskeyConfirmButtons } from "@/components/passkey_confirm_buttons"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountResource } from "@/hooks/use_account_resource"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, fetchApiJson, findApiError } from "@/lib/api_client"
import type { AccountDiscordWebhook, AccountWebhookDelivery, AccountWebhookFailureReason } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { describePasskeyError, passkeysAreSupported, setAccountDiscordWebhookWithPasskey } from "@/lib/passkey_access"
import { formatShortTime } from "@/lib/time_formatting"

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

function describeMessageFailure({ last_failure_reason: failureReason, last_response_status: responseStatus }: AccountWebhookDelivery): string {
  if (failureReason === null) return ""
  if (failureReason === "http_status") return `Discord answered ${responseStatus}`
  return messageFailureDescriptions[failureReason] ?? failureReason
}

function describeLatestMessage(latestMessage: AccountWebhookDelivery): string {
  const timeText = formatShortTime(latestMessage.created_at)
  if (latestMessage.status === "delivered") return `Last message sent ${timeText}.`
  const reasonText = describeMessageFailure(latestMessage)
  if (latestMessage.status === "failed") return `Last message (${timeText}) didn't go out: ${reasonText || "it gave up"}.`
  if (!latestMessage.attempt_count) return `Last message (${timeText}) is on its way.`
  const nextText = latestMessage.next_attempt_at ? `, trying again ${formatShortTime(latestMessage.next_attempt_at)}` : ""
  return `Last message (${timeText}) not sent yet: ${reasonText || "retrying"}${nextText}.`
}

export function AccountDiscordWebhookSettings() {
  const { refreshSessionIfEnded } = useAccountSession()
  const { resource: discordWebhook, loadError, reload: reloadDiscordWebhook, setResource: setDiscordWebhook } = useAccountResource<AccountDiscordWebhook>("/api/v1/account/discord-webhook")
  const [sheetIsOpen, setSheetIsOpen] = useState(false)
  // The sheet shows the URL field instead of the webhook.
  const [showsUrlForm, setShowsUrlForm] = useState(false)
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)
  const [isSendingTest, setIsSendingTest] = useState(false)

  const latestMessageIsPending = discordWebhook?.latest_message?.status === "pending"
  useEffect(() => {
    if (!latestMessageIsPending) return
    const refreshTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") void reloadDiscordWebhook()
    }, pendingMessageRefreshMilliseconds)
    return () => window.clearInterval(refreshTimer)
  }, [latestMessageIsPending, reloadDiscordWebhook])

  async function handleActionFailure(actionFailure: unknown) {
    if (await refreshSessionIfEnded(actionFailure)) return
    toast.error(describePasskeyError(actionFailure))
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
  let rowValueText: string | undefined
  if (isDeletedInDiscord) rowValueText = "Gone in Discord"
  else if (discordWebhook) rowValueText = discordWebhookId ?? "Off"
  let sheetTitle = "Discord"
  if (showsUrlForm) sheetTitle = discordWebhookId ? "Change Discord webhook" : "Set a Discord webhook"
  return (
    <>
      <AccountSettingsRow
        id="settings_discord_row"
        title="Discord"
        valueText={rowValueText}
        valueIsMonospace={Boolean(discordWebhookId) && !isDeletedInDiscord}
        valueIsProblem={isDeletedInDiscord}
        loadError={loadError}
        onOpen={() => setSheetIsOpen(true)}
      />
      <ResponsiveSheet
        isOpen={sheetIsOpen}
        onOpenChange={(nextIsOpen) => {
          if (passkeyPromptIsOpen) return
          setSheetIsOpen(nextIsOpen)
          if (!nextIsOpen) setShowsUrlForm(false)
        }}
        title={sheetTitle}
        description={showsUrlForm ? "In Discord: channel settings, Integrations, Webhooks, Copy Webhook URL. A forum channel's URL needs ?thread_id= and a post's id." : undefined}
        testId="settings_discord_sheet"
      >
        {showsUrlForm ? (
          <DiscordWebhookURLForm
            passkeyPromptIsOpen={passkeyPromptIsOpen}
            onPasskeyPromptChange={setPasskeyPromptIsOpen}
            onBack={() => setShowsUrlForm(false)}
            onSaved={(updatedDiscordWebhook) => {
              setDiscordWebhook(updatedDiscordWebhook)
              setShowsUrlForm(false)
              toast.success("Discord webhook set. Send a test message to check it.")
            }}
          />
        ) : (
          <div className="flex flex-col gap-3">
            <LoadState
              name="your Discord webhook"
              loadError={loadError}
              neverLoaded={discordWebhook === null}
              skeleton={<Skeleton className="h-16 w-full rounded-2xl" />}
              onRetry={() => void reloadDiscordWebhook()}
            />
            {discordWebhook ? (
              <>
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
                  <ErrorAlert id="settings_discord_webhook_deleted">
                    Discord says this webhook (or its thread) is gone, so messages stopped
                    {discordWebhook.deleted_in_discord_at ? ` (${formatShortTime(discordWebhook.deleted_in_discord_at)})` : ""}. Make a new
                    one in Discord and set it here.
                  </ErrorAlert>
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
                    <ConfirmDialog
                      trigger={
                        <Button id="settings_remove_discord_webhook_button" type="button" variant="ghost" className={touchTargetButtonClassName}>
                          Remove
                        </Button>
                      }
                      title="Remove the Discord webhook?"
                      description="The channel gets no more messages, and ones not sent yet stop. The webhook stays in Discord until you delete it there."
                      confirmContent="Remove"
                      confirmButtonId="settings_confirm_remove_discord_webhook_button"
                      onConfirm={() => void removeDiscordWebhook()}
                    />
                  ) : null}
                </div>
              </>
            ) : null}
          </div>
        )}
      </ResponsiveSheet>
    </>
  )
}

// The Discord sheet's URL step: the URL, then a fresh passkey check of this account.
// The URLs the API takes (backend account_webhooks/service.py): Discord's "Copy Webhook URL", and for a forum or media
// channel, whose webhook posts only into a thread, the same with `?thread_id=<thread id>`.
const discordWebhookHosts = new Set(["discord.com", "ptb.discord.com", "canary.discord.com", "discordapp.com"])
const discordWebhookPathPattern = /^\/api(\/v\d{1,2})?\/webhooks\/\d{15,20}\/[A-Za-z0-9_-]{20,200}\/?$/
const discordThreadQueryPattern = /^\?thread_id=\d{15,20}$/

function checkDiscordWebhookUrl(typedUrl: string): string {
  if (!typedUrl) return "Paste the webhook URL from Discord."
  let parsedUrl: URL
  try {
    parsedUrl = new URL(typedUrl)
  } catch {
    return "That's not a URL. It starts with https://discord.com/api/webhooks/."
  }
  const isDiscordWebhookUrl =
    parsedUrl.protocol === "https:" &&
    discordWebhookHosts.has(parsedUrl.hostname) &&
    !parsedUrl.port &&
    (!parsedUrl.search || discordThreadQueryPattern.test(parsedUrl.search)) &&
    !parsedUrl.hash &&
    discordWebhookPathPattern.test(parsedUrl.pathname)
  return isDiscordWebhookUrl ? "" : "Use the URL from Discord's Copy Webhook URL: https://discord.com/api/webhooks/…"
}

function DiscordWebhookURLForm({
  passkeyPromptIsOpen,
  onPasskeyPromptChange,
  onBack,
  onSaved,
}: {
  passkeyPromptIsOpen: boolean
  onPasskeyPromptChange(passkeyPromptIsOpen: boolean): void
  onBack(): void
  onSaved(updatedDiscordWebhook: AccountDiscordWebhook): void
}) {
  const { refreshSessionIfEnded } = useAccountSession()
  // The URL holds the webhook's token: it lives only in this form, gone once the form unmounts.
  const [typedUrl, setTypedUrl] = useState("")
  const [urlError, setUrlError] = useState("")
  const [saveError, setSaveError] = useState("")

  async function confirmWithPasskey(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    setSaveError("")
    const trimmedUrl = typedUrl.trim()
    const nextUrlError = checkDiscordWebhookUrl(trimmedUrl)
    setUrlError(nextUrlError)
    if (nextUrlError) return
    onPasskeyPromptChange(true)
    try {
      onSaved(await setAccountDiscordWebhookWithPasskey(trimmedUrl))
    } catch (saveFailure) {
      if (await refreshSessionIfEnded(saveFailure)) return
      const apiError = findApiError(saveFailure)
      if (apiError?.field === "url" || apiError?.code === "discord_webhook_url_invalid") setUrlError(describeError(saveFailure))
      else setSaveError(describePasskeyError(saveFailure))
    } finally {
      onPasskeyPromptChange(false)
    }
  }

  return (
    <form onSubmit={(submitEvent) => void confirmWithPasskey(submitEvent)} noValidate className="flex flex-col">
      <Field data-invalid={Boolean(urlError) || undefined}>
        <FieldLabel htmlFor="settings_discord_webhook_url_input">Webhook URL</FieldLabel>
        <Input
          id="settings_discord_webhook_url_input"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="off"
          placeholder="e.g. https://discord.com/api/webhooks/…"
          value={typedUrl}
          aria-invalid={Boolean(urlError)}
          onChange={(changeEvent) => {
            setTypedUrl(changeEvent.target.value)
            setUrlError("")
            setSaveError("")
          }}
          className="h-12 rounded-xl px-3.5 font-mono text-base"
        />
        <FieldError id="settings_discord_webhook_url_error">{urlError}</FieldError>
      </Field>
      <ErrorAlert id="settings_discord_webhook_change_message" className="mt-4">{saveError}</ErrorAlert>
      <PasskeyConfirmButtons confirmButtonId="settings_confirm_discord_webhook_button" passkeyPromptIsOpen={passkeyPromptIsOpen} onBack={onBack} />
    </form>
  )
}

// How often an operator alert that lasts is sent to Discord again; only on the operator's account. The API takes any whole
// hour from 0 to 168, and one set there shows beside these choices too.
const operatorAlertRepeatHourChoices = [0, 1, 2, 4, 8, 12, 24]

function describeOperatorAlertRepeatHours(repeatHours: number): string {
  if (repeatHours === 0) return "Off, alert once"
  return repeatHours === 1 ? "Every hour" : `Every ${repeatHours} hours`
}

function OperatorAlertRepeatField({
  repeatHours,
  onSaved,
  onActionFailure,
}: {
  repeatHours: number
  onSaved(updatedDiscordWebhook: AccountDiscordWebhook): void
  onActionFailure(actionFailure: unknown): Promise<void>
}) {
  const [isSaving, setIsSaving] = useState(false)
  const repeatHourChoices = operatorAlertRepeatHourChoices.includes(repeatHours)
    ? operatorAlertRepeatHourChoices
    : [...operatorAlertRepeatHourChoices, repeatHours].sort((left, right) => left - right)

  async function saveRepeatHours(nextRepeatHours: number) {
    setIsSaving(true)
    try {
      const updatedDiscordWebhook = await fetchApiJson<AccountDiscordWebhook>("/api/v1/account/discord-webhook/operator-alert-repeat", {
        method: "PUT",
        body: { operator_alert_repeat_hours: nextRepeatHours },
      })
      onSaved(updatedDiscordWebhook)
      toast.success(nextRepeatHours === 0 ? "Alert reminders off." : `Alert reminders ${describeOperatorAlertRepeatHours(nextRepeatHours).toLowerCase()}.`)
    } catch (saveFailure) {
      await onActionFailure(saveFailure)
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <Field>
      <FieldLabel htmlFor="settings_operator_alert_repeat_select">Alert reminders</FieldLabel>
      <Select value={String(repeatHours)} disabled={isSaving} onValueChange={(nextValue) => void saveRepeatHours(Number(nextValue))}>
        <SelectTrigger id="settings_operator_alert_repeat_select" className="h-12! w-full rounded-xl text-base">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {repeatHourChoices.map((repeatHourChoice) => (
            <SelectItem key={repeatHourChoice} value={String(repeatHourChoice)} className="min-h-11">
              {describeOperatorAlertRepeatHours(repeatHourChoice)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="px-1 text-sm text-muted-foreground">
        How often a problem that needs you is sent here again while it lasts. Activity shows each one either way.
      </p>
    </Field>
  )
}
