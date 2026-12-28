// The webhook sheet's URL step (account_webhook_settings.tsx): the URL, then a fresh passkey check of this account.
import { useState, type FormEvent } from "react"

import { ErrorAlert } from "@/components/error_alert"
import { PasskeyConfirmButtons } from "@/components/passkey_confirm_buttons"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, findApiError } from "@/lib/api_client"
import type { ChangedAccountWebhook } from "@/lib/api_types"
import { describePasskeyError, setAccountWebhookWithPasskey } from "@/lib/passkey_access"

// The API takes only https:// from the public internet. A page served over http is a local stack, whose webhook receiver
// is on http too.
const webhookUrlProtocols = new Set(["https:", window.location.protocol])

const maximumWebhookUrlLength = 2048

export function AccountWebhookURLForm({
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
