// The Discord sheet's URL step (account_discord_webhook_settings.tsx): the URL, then a fresh passkey check of this account.
import { useState, type FormEvent } from "react"

import { PasskeyConfirmButtons } from "@/components/passkey_confirm_buttons"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, findApiError, sessionHasEnded } from "@/lib/api_client"
import type { AccountDiscordWebhook } from "@/lib/api_types"
import { describePasskeyError, setAccountDiscordWebhookWithPasskey } from "@/lib/passkey_access"

// The URLs the API takes (backend discord_webhook_urls.py): Discord's "Copy Webhook URL", and for a forum or media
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

export function DiscordWebhookUrlForm({
  onPasskeyPromptChange,
  onBack,
  onSaved,
}: {
  onPasskeyPromptChange(passkeyPromptIsOpen: boolean): void
  onBack(): void
  onSaved(updatedDiscordWebhook: AccountDiscordWebhook): void
}) {
  const { refreshAccountSession } = useAccountSession()
  // The URL holds the webhook's token: it lives only in this form, gone once the form unmounts.
  const [typedUrl, setTypedUrl] = useState("")
  const [urlError, setUrlError] = useState("")
  const [saveError, setSaveError] = useState("")
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)

  function changePasskeyPromptState(nextPasskeyPromptIsOpen: boolean) {
    setPasskeyPromptIsOpen(nextPasskeyPromptIsOpen)
    onPasskeyPromptChange(nextPasskeyPromptIsOpen)
  }

  async function confirmWithPasskey(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    setSaveError("")
    const trimmedUrl = typedUrl.trim()
    const nextUrlError = checkDiscordWebhookUrl(trimmedUrl)
    setUrlError(nextUrlError)
    if (nextUrlError) return
    changePasskeyPromptState(true)
    try {
      const updatedDiscordWebhook = await setAccountDiscordWebhookWithPasskey(trimmedUrl)
      changePasskeyPromptState(false)
      onSaved(updatedDiscordWebhook)
    } catch (saveFailure) {
      changePasskeyPromptState(false)
      if (sessionHasEnded(saveFailure)) {
        await refreshAccountSession()
        return
      }
      const apiError = findApiError(saveFailure)
      if (apiError?.field === "url" || apiError?.code === "discord_webhook_url_invalid") setUrlError(describeError(saveFailure))
      else setSaveError(describePasskeyError(saveFailure))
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
      {saveError ? (
        <Alert id="settings_discord_webhook_change_message" variant="destructive" className="mt-4">
          <AlertDescription>{saveError}</AlertDescription>
        </Alert>
      ) : null}
      <PasskeyConfirmButtons confirmButtonId="settings_confirm_discord_webhook_button" passkeyPromptIsOpen={passkeyPromptIsOpen} onBack={onBack} />
    </form>
  )
}
