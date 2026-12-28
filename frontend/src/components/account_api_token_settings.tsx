// `/settings`' "API tokens" row (count) and its sheet: tokens the account's own server sends as `Authorization: Bearer
// pay_tok_...` on the invoice routes. The sheet lists name, made and last used, and revokes after an AlertDialog; "Make
// an API token" turns it into a name field and a fresh passkey check, then shows the token once until "Done". Each acts
// at once.
import { KeyRound, Plus, Trash2 } from "lucide-react"
import { useState, type FormEvent } from "react"
import { toast } from "sonner"

import { AccountSettingsRow } from "@/components/account_settings_row"
import { ConfirmDialog } from "@/components/confirm_dialog"
import { ErrorAlert } from "@/components/error_alert"
import { LoadState } from "@/components/load_state"
import { PasskeyConfirmButtons } from "@/components/passkey_confirm_buttons"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { useAccountResource } from "@/hooks/use_account_resource"
import { useAccountSession } from "@/hooks/use_account_session"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountAPIToken, AccountAPITokenList, CreatedAccountAPIToken } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { createApiTokenWithPasskey, describePasskeyError, passkeysAreSupported } from "@/lib/passkey_access"
import { formatShortTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"

// What the sheet shows: the list, the new token's name and passkey check, or the token just made, which shows once and
// is gone with this step.
type APITokenSheetStep = { kind: "list" } | { kind: "naming" } | { kind: "created"; createdApiToken: CreatedAccountAPIToken }

const sheetTitles: Record<APITokenSheetStep["kind"], string> = { list: "API tokens", naming: "Make an API token", created: "Copy your token" }

export function AccountAPITokenSettings() {
  const { refreshSessionIfEnded } = useAccountSession()
  const apiTokenList = useAccountResource<AccountAPITokenList>("/api/v1/account/api-tokens")
  const apiTokens = apiTokenList.resource?.items
  const [sheetIsOpen, setSheetIsOpen] = useState(false)
  const [sheetStep, setSheetStep] = useState<APITokenSheetStep>({ kind: "list" })
  const [passkeyPromptIsOpen, setPasskeyPromptIsOpen] = useState(false)

  function changeSheetOpenState(nextIsOpen: boolean) {
    if (passkeyPromptIsOpen) return
    setSheetIsOpen(nextIsOpen)
    if (!nextIsOpen) setSheetStep({ kind: "list" })
  }

  async function revokeApiToken(apiToken: AccountAPIToken) {
    try {
      await fetchApiJson<unknown>(`/api/v1/account/api-tokens/${apiToken.id}`, { method: "DELETE" })
      toast.success(`Token "${apiToken.name}" revoked.`)
      await apiTokenList.reload()
    } catch (revokeFailure) {
      if (await refreshSessionIfEnded(revokeFailure)) return
      toast.error(describeError(revokeFailure))
    }
  }

  return (
    <>
      <AccountSettingsRow
        id="settings_api_tokens_row"
        title="API tokens"
        valueText={apiTokens && (apiTokens.length || "None")}
        loadError={apiTokenList.loadError}
        onOpen={() => setSheetIsOpen(true)}
      />
      <ResponsiveSheet
        isOpen={sheetIsOpen}
        onOpenChange={changeSheetOpenState}
        title={sheetTitles[sheetStep.kind]}
        description={sheetStep.kind === "created" ? "This is the only time it shows. Put it in your server's settings now." : undefined}
        testId="settings_api_tokens_sheet"
      >
        {sheetStep.kind === "created" ? (
          <div className="flex flex-col">
            <TapToCopyButton
              id="settings_created_api_token"
              textToCopy={sheetStep.createdApiToken.token}
              accessibleLabel="Copy the API token"
              className="rounded-xl border px-3.5 py-3 text-left font-mono text-[15px] break-all"
            >
              {sheetStep.createdApiToken.token}
            </TapToCopyButton>
            <Button
              id="settings_api_token_done_button"
              type="button"
              className={cn(primaryActionButtonClassName, "mt-8 w-full")}
              onClick={() => {
                toast.success(`Token "${sheetStep.createdApiToken.name}" made.`)
                setSheetStep({ kind: "list" })
              }}
            >
              Done
            </Button>
          </div>
        ) : sheetStep.kind === "naming" ? (
          <APITokenNamingForm
            passkeyPromptIsOpen={passkeyPromptIsOpen}
            onPasskeyPromptChange={setPasskeyPromptIsOpen}
            onCreated={(createdApiToken) => {
              setSheetStep({ kind: "created", createdApiToken })
              void apiTokenList.reload()
            }}
            onBack={() => setSheetStep({ kind: "list" })}
          />
        ) : (
          <div className="flex flex-col gap-3">
            <LoadState
              name="your API tokens"
              loadError={apiTokenList.loadError}
              neverLoaded={!apiTokens}
              skeleton={<Skeleton className="h-16 w-full rounded-2xl" />}
              onRetry={() => void apiTokenList.reload()}
            />
            {apiTokens?.length ? (
              <ItemGroup className="gap-2">
                {apiTokens.map((apiToken) => (
                  <Item key={apiToken.id} variant="outline" className="min-h-14 rounded-2xl" data-testid="settings_api_token_row">
                    <ItemMedia variant="icon">
                      <KeyRound />
                    </ItemMedia>
                    <ItemContent className="min-w-0">
                      <ItemTitle className="break-words">{apiToken.name}</ItemTitle>
                      <ItemDescription>
                        Made {formatShortTime(apiToken.created_at)}
                        {apiToken.last_used_at ? `, last used ${formatShortTime(apiToken.last_used_at)}` : ", never used"}
                      </ItemDescription>
                    </ItemContent>
                    <ItemActions className="gap-0">
                      <ConfirmDialog
                        trigger={
                          <Button
                            type="button"
                            variant="ghost"
                            className={touchTargetButtonClassName}
                            aria-label={`Revoke token ${apiToken.name}`}
                            data-testid="settings_revoke_api_token_button"
                          >
                            <Trash2 />
                          </Button>
                        }
                        title={`Revoke "${apiToken.name}"?`}
                        description="A server using it can't create or read invoices anymore. Invoices it made stay as they are."
                        confirmContent="Revoke"
                        confirmButtonId="settings_confirm_revoke_api_token_button"
                        onConfirm={() => void revokeApiToken(apiToken)}
                      />
                    </ItemActions>
                  </Item>
                ))}
              </ItemGroup>
            ) : null}
            {apiTokens?.length === 0 ? (
              <Empty className="p-4">
                <EmptyHeader>
                  <EmptyTitle>No tokens yet</EmptyTitle>
                </EmptyHeader>
              </Empty>
            ) : null}
            {passkeysAreSupported() ? (
              <Button
                id="settings_create_api_token_button"
                type="button"
                variant="secondary"
                className={cn(touchTargetButtonClassName, "w-full")}
                onClick={() => setSheetStep({ kind: "naming" })}
              >
                <Plus />
                Make an API token
              </Button>
            ) : null}
          </div>
        )}
      </ResponsiveSheet>
    </>
  )
}

const maximumTokenNameLength = 100

// A name, then the passkey check; the API answers the token, which the sheet shows next.
function APITokenNamingForm({
  passkeyPromptIsOpen,
  onPasskeyPromptChange,
  onCreated,
  onBack,
}: {
  passkeyPromptIsOpen: boolean
  onPasskeyPromptChange(passkeyPromptIsOpen: boolean): void
  onCreated(createdApiToken: CreatedAccountAPIToken): void
  onBack(): void
}) {
  const { refreshSessionIfEnded } = useAccountSession()
  const [tokenName, setTokenName] = useState("")
  const [tokenNameError, setTokenNameError] = useState("")
  const [creationError, setCreationError] = useState("")

  async function confirmWithPasskey(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    setCreationError("")
    const trimmedName = tokenName.trim()
    if (!trimmedName) {
      setTokenNameError("Name it after the server that uses it, like “My shop”.")
      return
    }
    if (trimmedName.length > maximumTokenNameLength) {
      setTokenNameError(`At most ${maximumTokenNameLength} characters.`)
      return
    }
    onPasskeyPromptChange(true)
    try {
      onCreated(await createApiTokenWithPasskey(trimmedName))
    } catch (creationFailure) {
      if (await refreshSessionIfEnded(creationFailure)) return
      setCreationError(describePasskeyError(creationFailure))
    } finally {
      onPasskeyPromptChange(false)
    }
  }

  return (
    <form onSubmit={(submitEvent) => void confirmWithPasskey(submitEvent)} noValidate className="flex flex-col">
      <Field data-invalid={Boolean(tokenNameError) || undefined}>
        <FieldLabel htmlFor="settings_api_token_name_input">Name</FieldLabel>
        <Input
          id="settings_api_token_name_input"
          autoComplete="off"
          placeholder="e.g. My shop"
          value={tokenName}
          aria-invalid={Boolean(tokenNameError)}
          onChange={(changeEvent) => {
            setTokenName(changeEvent.target.value)
            setTokenNameError("")
            setCreationError("")
          }}
          className="h-12 rounded-xl px-3.5 text-base"
        />
        <FieldError>{tokenNameError}</FieldError>
      </Field>
      <ErrorAlert id="settings_api_token_message" className="mt-4">{creationError}</ErrorAlert>
      <PasskeyConfirmButtons confirmButtonId="settings_confirm_api_token_button" passkeyPromptIsOpen={passkeyPromptIsOpen} onBack={onBack} />
    </form>
  )
}
