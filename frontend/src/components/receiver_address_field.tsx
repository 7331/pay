// The field for a pasted address or transaction hash, and the receiver address with its label and error as `/`, the
// account sheet's sign-up and `/settings`' payout address change ask for it.
import { ClipboardPaste, X } from "lucide-react"
import type { KeyboardEvent, ReactNode } from "react"

import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupTextarea } from "@/components/ui/input-group"
import { addressPattern } from "@/lib/amount_formatting"
import { cn } from "@/lib/class_names"

// Missing on a page served over http, and in browsers that keep the clipboard to themselves.
const clipboardCanBeRead = typeof navigator.clipboard?.readText === "function"

// A long code without spaces (an address, a transaction hash) on as many mono lines as it needs: spaces and line breaks
// of a paste are dropped, Enter submits the form like a one-line input. "Paste" inside it while it's empty, then "Clear".
export function PastedCodeField({
  inputId,
  codeText,
  placeholder,
  pasteButtonId,
  pasteButtonText,
  clearButtonLabel,
  focusesOnMount = false,
  isDisabled = false,
  isInvalid = false,
  errorId,
  className,
  onCodeTextChange,
  onPasteBlocked,
}: {
  inputId: string
  codeText: string
  placeholder: string
  pasteButtonId: string
  pasteButtonText: string
  clearButtonLabel: string
  // Set when a tap revealed the field, so typing can start at once.
  focusesOnMount?: boolean
  isDisabled?: boolean
  isInvalid?: boolean
  // The shown error's element.
  errorId?: string
  className?: string
  onCodeTextChange(nextCodeText: string): void
  onPasteBlocked(): void
}) {
  const changeCodeText = (nextCodeText: string) => onCodeTextChange(nextCodeText.replace(/\s+/g, ""))

  async function pasteCodeText() {
    try {
      changeCodeText(await navigator.clipboard.readText())
    } catch (pasteFailure) {
      console.warn("Couldn't read the clipboard.", pasteFailure)
      onPasteBlocked()
    }
  }

  function submitOnEnterKey(keyboardEvent: KeyboardEvent<HTMLTextAreaElement>) {
    if (keyboardEvent.key !== "Enter" || keyboardEvent.nativeEvent.isComposing) return
    keyboardEvent.preventDefault()
    keyboardEvent.currentTarget.form?.requestSubmit()
  }

  return (
    <InputGroup className="min-h-12 rounded-xl">
      <InputGroupTextarea
        id={inputId}
        rows={1}
        autoFocus={focusesOnMount}
        autoComplete="off"
        spellCheck={false}
        autoCapitalize="off"
        autoCorrect="off"
        placeholder={placeholder}
        value={codeText}
        disabled={isDisabled}
        aria-invalid={isInvalid}
        aria-describedby={errorId}
        onChange={(changeEvent) => changeCodeText(changeEvent.target.value)}
        onKeyDown={submitOnEnterKey}
        className={cn("min-h-0 px-3.5 py-3 font-mono text-[15px] leading-6 break-all placeholder:font-sans placeholder:text-muted-foreground", className)}
      />
      <InputGroupAddon align="inline-end">
        {codeText ? (
          <InputGroupButton size="icon-sm" className="size-11 rounded-lg" aria-label={clearButtonLabel} onClick={() => onCodeTextChange("")}>
            <X />
          </InputGroupButton>
        ) : null}
        {!codeText && clipboardCanBeRead ? (
          <InputGroupButton id={pasteButtonId} size="sm" className="h-11 rounded-lg px-3" onClick={() => void pasteCodeText()}>
            <ClipboardPaste /> {pasteButtonText}
          </InputGroupButton>
        ) : null}
      </InputGroupAddon>
    </InputGroup>
  )
}

export function ReceiverAddressField({
  inputId,
  errorId,
  pasteButtonId,
  label,
  labelIsHidden = false,
  focusesOnMount,
  placeholder,
  addressText,
  errorText,
  description,
  onAddressTextChange,
  onErrorTextChange,
}: {
  inputId: string
  errorId: string
  pasteButtonId: string
  label: string
  // For screen readers only, where the placeholder and the page already say what the field is (`/`).
  labelIsHidden?: boolean
  focusesOnMount?: boolean
  placeholder: string
  addressText: string
  errorText: string
  description?: ReactNode
  onAddressTextChange(nextAddressText: string): void
  onErrorTextChange(nextErrorText: string): void
}) {
  const addressLooksWrong = Boolean(addressText.trim()) && !addressPattern.test(addressText.trim())

  return (
    <Field data-invalid={Boolean(errorText) || undefined}>
      <FieldLabel htmlFor={inputId} className={labelIsHidden ? "sr-only" : undefined}>
        {label}
      </FieldLabel>
      <PastedCodeField
        inputId={inputId}
        codeText={addressText}
        placeholder={placeholder}
        pasteButtonId={pasteButtonId}
        pasteButtonText="Paste"
        clearButtonLabel="Clear the address"
        focusesOnMount={focusesOnMount}
        isInvalid={Boolean(errorText) || addressLooksWrong}
        errorId={errorText ? errorId : undefined}
        onCodeTextChange={(nextAddressText) => {
          onAddressTextChange(nextAddressText)
          onErrorTextChange("")
        }}
        onPasteBlocked={() => onErrorTextChange("The browser didn't allow reading the clipboard: long-press the field and paste.")}
      />
      {description ? <FieldDescription>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{errorText}</FieldError>
    </Field>
  )
}
