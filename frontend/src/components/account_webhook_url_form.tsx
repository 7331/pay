// The webhook sheet's URL step (account_webhook_settings.tsx): the URL, then a fresh passkey check of this account.
import { ArrowLeft, Fingerprint } from "lucide-react"
import { useState, type FormEvent } from "react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, findRefusedFieldName, sessionHasEnded } from "@/lib/api_client"
import type { ChangedAccountWebhook } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { describePasskeyError, setAccountWebhookWithPasskey } from "@/lib/passkey_access"

export function AccountWebhookUrlForm({
  currentWebhookUrl,
  onPasskeyPromptChange,
  onBack,
  onSaved,
}: {
  currentWebhookUrl: string | null
  onPasskeyPromptChange(passkeyPromptIsOpen: boolean): void
  onBack(): void
  onSaved(updatedWebhook: ChangedAccountWebhook): void
}) {
  const { refreshAccountSession } = useAccountSession()
  const [webhookUrlText, setWebhookUrlText] = useState(currentWebhookUrl ?? "")
  const [webhookUrlError, setWebhookUrlError] = useState("")
  const [saveError, setSaveError] = useState("")
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)

  function changePasskeyPromptState(nextPasskeyPromptIsOpen: boolean) {
    setPasskeyPromptIsOpen(nextPasskeyPromptIsOpen)
    onPasskeyPromptChange(nextPasskeyPromptIsOpen)
  }

  async function confirmWithPasskey(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    setSaveError("")
    const trimmedUrl = webhookUrlText.trim()
    let nextUrlError = ""
    try {
      if (!trimmedUrl) nextUrlError = "Paste your server's webhook URL."
      else if (!/^https?:$/.test(new URL(trimmedUrl).protocol)) nextUrlError = "Use an https:// URL."
    } catch {
      nextUrlError = "That's not a URL. It starts with https://."
    }
    setWebhookUrlError(nextUrlError)
    if (nextUrlError) return
    changePasskeyPromptState(true)
    try {
      const updatedWebhook = await setAccountWebhookWithPasskey(trimmedUrl)
      changePasskeyPromptState(false)
      onSaved(updatedWebhook)
    } catch (saveFailure) {
      changePasskeyPromptState(false)
      if (sessionHasEnded(saveFailure)) {
        await refreshAccountSession()
        return
      }
      if (findRefusedFieldName(saveFailure) === "url") setWebhookUrlError(describeError(saveFailure))
      else setSaveError(describePasskeyError(saveFailure))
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
          maxLength={2048}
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
      {saveError ? (
        <Alert id="settings_webhook_change_message" variant="destructive" className="mt-4">
          <AlertDescription>{saveError}</AlertDescription>
        </Alert>
      ) : null}
      <Button id="settings_confirm_webhook_button" type="submit" className={cn(primaryActionButtonClassName, "mt-6 w-full")} disabled={passkeyPromptIsOpen}>
        {passkeyPromptIsOpen ? <Spinner /> : <Fingerprint />}
        {passkeyPromptIsOpen ? "Waiting for your passkey…" : "Confirm with passkey"}
      </Button>
      <Button type="button" variant="ghost" className={cn(touchTargetButtonClassName, "mt-2 w-full")} disabled={passkeyPromptIsOpen} onClick={onBack}>
        <ArrowLeft /> Back
      </Button>
    </form>
  )
}
