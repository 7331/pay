// The end of every settings form that asks for a fresh passkey check: the confirm button, and "Back" where the form is
// one step of its sheet.
import { ArrowLeft, Fingerprint } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { passkeysAreSupported } from "@/lib/passkey_access"

export function PasskeyConfirmButtons({
  confirmButtonId,
  passkeyPromptIsOpen,
  onBack,
}: {
  confirmButtonId: string
  passkeyPromptIsOpen: boolean
  onBack?(): void
}) {
  return (
    <>
      <Button id={confirmButtonId} type="submit" className={cn(primaryActionButtonClassName, "mt-6 w-full")} disabled={passkeyPromptIsOpen || !passkeysAreSupported()}>
        {passkeyPromptIsOpen ? <Spinner /> : <Fingerprint />}
        {passkeyPromptIsOpen ? "Waiting for your passkey…" : "Confirm with passkey"}
      </Button>
      {onBack ? (
        <Button type="button" variant="ghost" className={cn(touchTargetButtonClassName, "mt-2 w-full")} disabled={passkeyPromptIsOpen} onClick={onBack}>
          <ArrowLeft /> Back
        </Button>
      ) : null}
    </>
  )
}
