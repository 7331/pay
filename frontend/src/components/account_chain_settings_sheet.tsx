// `/settings`' "Coins and networks" sheet (PLAN.md section 10), one section per network that takes invoices: its coins
// to tick, then that network's defaults for invoices made without them: the payment window in minutes and the accepted
// shortfall in percent (empty: the server's default, which `/chains` names). Only an empty field means the default:
// minutes or confirmations the browser could not read (`validity.badInput`, whose value reads "") are field errors, and
// the shortfall is a text field that reads a decimal comma as a point. An EVM network says it counts a payment final at
// its finalized block (no count to set, PLAN.md section 4); a Monero network holds its wallet (changed only behind a
// fresh passkey check, account_monero_wallet_settings.tsx) and, once it takes XMR, its confirmations. "Save" sends only
// what changed, in one `PATCH /api/v1/account`; invoices already made keep the terms they were made with.
import { useState, type FormEvent } from "react"
import { toast } from "sonner"

import { AcceptedCoinPicker } from "@/components/accepted_coin_picker"
import { AccountMoneroWalletSettings } from "@/components/account_monero_wallet_settings"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import { useChainList } from "@/hooks/use_chain_list"
import { describeError } from "@/lib/api_client"
import { normalizeUnderpaymentTolerancePercentText } from "@/lib/underpayment_tolerance_percent_text"
import type { AccountChainSettings, AccountSession, ListedChain, UpdateAccountRequest } from "@/lib/api_types"
import { saveAccountSettings } from "@/lib/account_settings_requests"
import { primaryActionButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"

const inputClassName = "h-12 w-full min-w-0 rounded-xl px-3.5 text-base"
const secondsPerMinute = 60

type ChainSettingsChange = NonNullable<UpdateAccountRequest["chain_settings"]>[string]

// What is typed or ticked on one network and not saved yet; a field left alone is missing. The minutes and confirmations
// are number fields: text the browser could not read is "" and counts as unreadable.
interface TypedChainSettings {
  acceptedSymbols?: string[]
  lifetimeMinutesText?: string
  lifetimeMinutesIsUnreadable?: boolean
  underpaymentTolerancePercentText?: string
  confirmationsText?: string
  confirmationsIsUnreadable?: boolean
}

function describeLifetimeMinutesProblem(minutesText: string, isUnreadable: boolean): string {
  if (!minutesText.trim() && !isUnreadable) return ""
  const minutes = Number(minutesText)
  return Number.isInteger(minutes) && minutes >= 5 && minutes <= 720 ? "" : "Whole minutes from 5 to 720, or empty for the default."
}

function describeUnderpaymentTolerancePercentProblem(percentText: string): string {
  const trimmedText = normalizeUnderpaymentTolerancePercentText(percentText)
  if (!trimmedText) return ""
  const percent = Number(trimmedText)
  return /^\d+(\.\d{1,2})?$/.test(trimmedText) && percent >= 0 && percent <= 5 ? "" : "From 0 to 5, at most 2 decimals, or empty for the default."
}

function describeConfirmationsProblem(countText: string, isUnreadable: boolean): string {
  if (!countText.trim() && !isUnreadable) return ""
  const count = Number(countText)
  return Number.isInteger(count) && count >= 1 && count <= 100 ? "" : "A whole number from 1 to 100, or empty for the default."
}

// The saved numbers as their fields show them; empty where the network's default stands.
function formatSavedTexts(savedSettings: AccountChainSettings | undefined) {
  const { invoice_lifetime_seconds: lifetimeSeconds, required_confirmations: confirmations } = savedSettings ?? {}
  return {
    lifetimeMinutesText: lifetimeSeconds == null ? "" : String(lifetimeSeconds / secondsPerMinute),
    underpaymentTolerancePercentText: savedSettings?.underpayment_tolerance_percent ?? "",
    confirmationsText: confirmations == null ? "" : String(confirmations),
  }
}

// Only typed fields are judged: a value saved through the API stands as it is.
function describeChainSettingsProblems(typedSettings: TypedChainSettings): ChainSettingsProblems {
  return {
    lifetimeMinutes: describeLifetimeMinutesProblem(typedSettings.lifetimeMinutesText ?? "", typedSettings.lifetimeMinutesIsUnreadable ?? false),
    underpaymentTolerancePercent: describeUnderpaymentTolerancePercentProblem(typedSettings.underpaymentTolerancePercentText ?? ""),
    confirmations: describeConfirmationsProblem(typedSettings.confirmationsText ?? "", typedSettings.confirmationsIsUnreadable ?? false),
  }
}

// One network's fields that differ from what is saved, null for an emptied one; null when nothing differs.
function collectChangedChainSettings(typedSettings: TypedChainSettings, savedSettings: AccountChainSettings | undefined): ChainSettingsChange | null {
  const savedTexts = formatSavedTexts(savedSettings)
  const change: ChainSettingsChange = {}
  const { acceptedSymbols, lifetimeMinutesText, underpaymentTolerancePercentText, confirmationsText } = typedSettings
  const savedSymbols = savedSettings?.accepted_assets ?? []
  if (acceptedSymbols && (acceptedSymbols.length !== savedSymbols.length || acceptedSymbols.some((symbol) => !savedSymbols.includes(symbol)))) {
    change.accepted_assets = acceptedSymbols
  }
  if (lifetimeMinutesText !== undefined && lifetimeMinutesText.trim() !== savedTexts.lifetimeMinutesText) {
    change.invoice_lifetime_seconds = lifetimeMinutesText.trim() ? Number(lifetimeMinutesText) * secondsPerMinute : null
  }
  if (underpaymentTolerancePercentText !== undefined && underpaymentTolerancePercentText.trim() !== savedTexts.underpaymentTolerancePercentText) {
    change.underpayment_tolerance_percent = normalizeUnderpaymentTolerancePercentText(underpaymentTolerancePercentText) || null
  }
  if (confirmationsText !== undefined && confirmationsText.trim() !== savedTexts.confirmationsText) {
    change.required_confirmations = confirmationsText.trim() ? Number(confirmationsText) : null
  }
  return Object.keys(change).length > 0 ? change : null
}

export function AccountChainSettingsSheet({ accountSession, isOpen, onClose }: { accountSession: AccountSession; isOpen: boolean; onClose(): void }) {
  const { setAccountSession, refreshAccountSession } = useAccountSession()
  const { chains, chainLoadError } = useChainList()
  const [typedSettingsByChain, setTypedSettingsByChain] = useState<Record<string, TypedChainSettings>>({})
  const [isSaving, setIsSaving] = useState(false)
  const [saveError, setSaveError] = useState("")

  const changedSettingsByChain: Record<string, ChainSettingsChange> = Object.fromEntries(
    Object.entries(typedSettingsByChain).flatMap(([chainId, typedSettings]) => {
      const change = collectChangedChainSettings(typedSettings, accountSession.chain_settings[chainId])
      return change ? [[chainId, change]] : []
    }),
  )
  const somethingChanged = Object.keys(changedSettingsByChain).length > 0
  const someFieldIsWrong = Object.values(typedSettingsByChain).some((typedSettings) => Object.values(describeChainSettingsProblems(typedSettings)).some(Boolean))

  function forgetTypedSettings() {
    setTypedSettingsByChain({})
    setSaveError("")
  }

  function changeTypedSettings(chainId: string, changedFields: TypedChainSettings) {
    setTypedSettingsByChain((currentSettings) => ({ ...currentSettings, [chainId]: { ...currentSettings[chainId], ...changedFields } }))
    setSaveError("")
  }

  function changeOpenState(nextIsOpen: boolean) {
    if (isSaving || nextIsOpen) return
    forgetTypedSettings()
    onClose()
  }

  async function saveChainSettings(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    if (!somethingChanged || someFieldIsWrong) return
    setSaveError("")
    setIsSaving(true)
    try {
      setAccountSession(await saveAccountSettings({ chain_settings: changedSettingsByChain }, refreshAccountSession))
      toast.success("Coins and network defaults saved.")
      forgetTypedSettings()
      onClose()
    } catch (saveFailure) {
      setSaveError(describeError(saveFailure))
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <ResponsiveSheet
      isOpen={isOpen}
      onOpenChange={changeOpenState}
      title="Coins and networks"
      description="Per network: the coins payers may use, and the time to pay and shortfall your invoices get when you don't set them."
      testId="settings_accepted_coins_sheet"
    >
      <form onSubmit={(submitEvent) => void saveChainSettings(submitEvent)} noValidate className="flex min-w-0 flex-col">
        <div className="flex min-w-0 flex-col gap-7">
          {chains ? (
            chains.map((chain) => (
              <ChainSettingsSection
                key={chain.id}
                chain={chain}
                savedSettings={accountSession.chain_settings[chain.id]}
                typedSettings={typedSettingsByChain[chain.id] ?? {}}
                onTypedSettingsChange={(changedFields) => changeTypedSettings(chain.id, changedFields)}
              />
            ))
          ) : chainLoadError ? null : (
            <Skeleton className="h-11 w-full rounded-full" />
          )}
        </div>
        {saveError || chainLoadError ? (
          <Alert id="settings_accepted_coins_message" variant="destructive" className="mt-4">
            <AlertDescription>{saveError || `Can't load the networks: ${chainLoadError}`}</AlertDescription>
          </Alert>
        ) : null}
        <Button
          id="settings_save_accepted_coins_button"
          type="submit"
          className={cn(primaryActionButtonClassName, "mt-6 w-full")}
          disabled={isSaving || !chains || !somethingChanged || someFieldIsWrong}
        >
          {isSaving ? <Spinner /> : null}
          {isSaving ? "Saving…" : "Save"}
        </Button>
      </form>
    </ResponsiveSheet>
  )
}

interface ChainSettingsProblems {
  lifetimeMinutes: string
  underpaymentTolerancePercent: string
  confirmations: string
}

function ChainSettingsSection({
  chain,
  savedSettings,
  typedSettings,
  onTypedSettingsChange,
}: {
  chain: ListedChain
  savedSettings: AccountChainSettings | undefined
  typedSettings: TypedChainSettings
  onTypedSettingsChange(changedFields: TypedChainSettings): void
}) {
  const isMonero = chain.kind === "monero"
  const { lifetimeMinutes: lifetimeMinutesProblem, underpaymentTolerancePercent: underpaymentTolerancePercentProblem, confirmations: confirmationsProblem } = describeChainSettingsProblems(typedSettings)
  const { lifetimeMinutesText, underpaymentTolerancePercentText, confirmationsText } = { ...formatSavedTexts(savedSettings), ...typedSettings }
  // A Monero network has no coins until the account has a wallet there, and takes no invoices before.
  const acceptedSymbols = typedSettings.acceptedSymbols ?? savedSettings?.accepted_assets ?? null
  const defaultLifetimeMinutes = chain.default_invoice_lifetime_seconds / secondsPerMinute
  return (
    <section id={`settings_chain_section_${chain.id}`} aria-labelledby={`settings_chain_title_${chain.id}`} className="flex min-w-0 flex-col gap-4">
      <h3 id={`settings_chain_title_${chain.id}`} className="text-base font-semibold">
        {chain.name}
      </h3>
      {isMonero ? <AccountMoneroWalletSettings moneroChainId={chain.id} /> : null}
      {acceptedSymbols ? (
        <>
          <AcceptedCoinPicker
            chainAssets={chain.assets}
            networkId={chain.id}
            networkName={chain.name}
            acceptedSymbols={acceptedSymbols}
            onAcceptedSymbolsChange={(nextSymbols) => onTypedSettingsChange({ acceptedSymbols: nextSymbols })}
          />
          {/* minmax(0, 1fr): a column never grows past half the sheet whatever its input's intrinsic width. */}
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-3">
            <Field data-invalid={Boolean(lifetimeMinutesProblem) || undefined} className="min-w-0">
              <FieldLabel htmlFor={`settings_lifetime_minutes_input_${chain.id}`}>Time to pay, min</FieldLabel>
              <Input
                id={`settings_lifetime_minutes_input_${chain.id}`}
                type="number"
                inputMode="numeric"
                min={5}
                max={720}
                step={1}
                autoComplete="off"
                placeholder={`Default (${defaultLifetimeMinutes})`}
                value={lifetimeMinutesText}
                aria-invalid={Boolean(lifetimeMinutesProblem)}
                aria-describedby={lifetimeMinutesProblem ? `settings_lifetime_minutes_error_${chain.id}` : undefined}
                onChange={(changeEvent) => onTypedSettingsChange({ lifetimeMinutesText: changeEvent.target.value })}
                // React skips onChange while an unreadable field's value stays "".
                onInput={(inputEvent) => onTypedSettingsChange({ lifetimeMinutesIsUnreadable: inputEvent.currentTarget.validity.badInput })}
                className={inputClassName}
              />
            </Field>
            <Field data-invalid={Boolean(underpaymentTolerancePercentProblem) || undefined} className="min-w-0">
              <FieldLabel htmlFor={`settings_underpayment_tolerance_percent_input_${chain.id}`}>Shortfall, %</FieldLabel>
              <Input
                id={`settings_underpayment_tolerance_percent_input_${chain.id}`}
                type="text"
                inputMode="decimal"
                autoComplete="off"
                placeholder={`Default (${chain.default_underpayment_tolerance_percent})`}
                value={underpaymentTolerancePercentText}
                aria-invalid={Boolean(underpaymentTolerancePercentProblem)}
                aria-describedby={underpaymentTolerancePercentProblem ? `settings_underpayment_tolerance_percent_error_${chain.id}` : undefined}
                onChange={(changeEvent) => onTypedSettingsChange({ underpaymentTolerancePercentText: changeEvent.target.value })}
                className={inputClassName}
              />
            </Field>
          </div>
          {lifetimeMinutesProblem ? <FieldError id={`settings_lifetime_minutes_error_${chain.id}`}>{lifetimeMinutesProblem}</FieldError> : null}
          {underpaymentTolerancePercentProblem ? <FieldError id={`settings_underpayment_tolerance_percent_error_${chain.id}`}>{underpaymentTolerancePercentProblem}</FieldError> : null}
          {isMonero ? (
            <Field data-invalid={Boolean(confirmationsProblem) || undefined}>
              <FieldLabel htmlFor={`settings_confirmations_input_${chain.id}`}>Confirmations</FieldLabel>
              <Input
                id={`settings_confirmations_input_${chain.id}`}
                type="number"
                inputMode="numeric"
                min={1}
                max={100}
                autoComplete="off"
                placeholder={`Default (${chain.required_confirmations ?? "…"})`}
                value={confirmationsText}
                aria-invalid={Boolean(confirmationsProblem)}
                aria-describedby={confirmationsProblem ? `settings_confirmations_error_${chain.id}` : `settings_confirmations_description_${chain.id}`}
                onChange={(changeEvent) => onTypedSettingsChange({ confirmationsText: changeEvent.target.value })}
                onInput={(inputEvent) => onTypedSettingsChange({ confirmationsIsUnreadable: inputEvent.currentTarget.validity.badInput })}
                className={inputClassName}
              />
              {confirmationsProblem ? (
                <FieldError id={`settings_confirmations_error_${chain.id}`}>{confirmationsProblem}</FieldError>
              ) : (
                <p id={`settings_confirmations_description_${chain.id}`} className="text-sm text-muted-foreground">
                  Blocks before an XMR payment counts. Fewer is faster but takes on the reorg risk.
                </p>
              )}
            </Field>
          ) : (
            <p id={`settings_finality_note_${chain.id}`} className="text-sm text-muted-foreground">
              A payment counts once {chain.name} marks its block finalized.
            </p>
          )}
        </>
      ) : isMonero ? (
        <p className="text-sm text-muted-foreground">Set a wallet to take XMR on this network.</p>
      ) : null}
    </section>
  )
}
