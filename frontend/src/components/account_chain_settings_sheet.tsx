// `/settings`' "Coins and networks" sheet, one section per network that takes invoices: its coins, then its defaults
// for invoices made without them, and on a Monero network its wallet and confirmations. A network the account turned off
// accepts no coin, so it shows only its switch. Only an empty field means the
// server's default; text the browser could not read is a field error. "Save" sends only what changed, in one
// `PATCH /api/v1/account`; invoices already made keep the terms they were made with.
import { type FormEvent, useState } from "react"
import { toast } from "sonner"

import { AcceptedCoinPicker } from "@/components/accepted_coin_picker"
import { AccountMoneroWalletSettings } from "@/components/account_monero_wallet_settings"
import { ErrorAlert } from "@/components/error_alert"
import { LoadState } from "@/components/load_state"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { useAccountSession } from "@/hooks/use_account_session"
import { useChainList, useChainStatuses } from "@/hooks/use_chain_list"
import { describeError } from "@/lib/api_client"
import type { AccountChainSettings, AccountSession, ListedChain, UpdateAccountRequest } from "@/lib/api_types"
import { primaryActionButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import {
  describeUnderpaymentTolerancePercentProblem,
  isValidLifetimeMinutes,
  maximumLifetimeMinutes,
  minimumLifetimeMinutes,
  normalizeUnderpaymentTolerancePercentText,
  secondsPerMinute,
} from "@/lib/invoice_payment_terms"

const inputClassName = "h-12 w-full min-w-0 rounded-xl px-3.5 text-base"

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
  return isValidLifetimeMinutes(Number(minutesText))
    ? ""
    : `Whole minutes from ${minimumLifetimeMinutes} to ${maximumLifetimeMinutes}, or empty for the default.`
}

function describeConfirmationsProblem(countText: string, isUnreadable: boolean): string {
  if (!countText.trim() && !isUnreadable) return ""
  const count = Number(countText)
  return Number.isInteger(count) && count >= 1 && count <= 100 ? "" : "A whole number from 1 to 100, or empty for the default."
}

// The saved values as their fields show them; empty where the network's default stands.
function formatSavedTexts(savedSettings: AccountChainSettings | undefined) {
  const formatFieldText = (savedValue: string | number | null | undefined) => (savedValue == null ? "" : String(savedValue))
  const lifetimeSeconds = savedSettings?.invoice_lifetime_seconds
  return {
    lifetimeMinutesText: formatFieldText(lifetimeSeconds && lifetimeSeconds / secondsPerMinute),
    underpaymentTolerancePercentText: formatFieldText(savedSettings?.underpayment_tolerance_percent),
    confirmationsText: formatFieldText(savedSettings?.required_confirmations),
  }
}

// Only typed fields are judged: a value saved through the API stands as it is.
function describeChainSettingsProblems({
  lifetimeMinutesText = "",
  lifetimeMinutesIsUnreadable = false,
  underpaymentTolerancePercentText = "",
  confirmationsText = "",
  confirmationsIsUnreadable = false,
}: TypedChainSettings) {
  return {
    lifetimeMinutes: describeLifetimeMinutesProblem(lifetimeMinutesText, lifetimeMinutesIsUnreadable),
    underpaymentTolerancePercent: describeUnderpaymentTolerancePercentProblem(underpaymentTolerancePercentText),
    confirmations: describeConfirmationsProblem(confirmationsText, confirmationsIsUnreadable),
  }
}

// One network's fields that differ from what is saved, null for an emptied one; null when nothing differs.
function collectChangedChainSettings(typedSettings: TypedChainSettings, savedSettings: AccountChainSettings | undefined): ChainSettingsChange | null {
  const savedTexts = formatSavedTexts(savedSettings)
  const change: ChainSettingsChange = {}
  const { acceptedSymbols, lifetimeMinutesText, underpaymentTolerancePercentText, confirmationsText } = typedSettings
  const savedSymbols = savedSettings?.accepted_assets
  if (acceptedSymbols && !(savedSymbols?.length === acceptedSymbols.length && acceptedSymbols.every((symbol) => savedSymbols.includes(symbol)))) {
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
  const { saveAccountSettings } = useAccountSession()
  const { chains, chainLoadError, retryChainList } = useChainList()
  const chainStatuses = useChainStatuses({ isWatching: isOpen })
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

  // Turning a network off forgets what else was typed on it: its fields go away, and a wrong one would block "Save" unseen.
  function changeNetwork(chain: ListedChain, { isOn }: { isOn: boolean }) {
    const savedSymbols = accountSession.chain_settings[chain.id]?.accepted_assets
    const startingSymbols = savedSymbols?.length ? savedSymbols : chain.default_accepted_assets
    setTypedSettingsByChain((currentSettings) => ({ ...currentSettings, [chain.id]: { acceptedSymbols: isOn ? startingSymbols : [] } }))
    setSaveError("")
  }

  function changeOpenState(nextIsOpen: boolean) {
    if (isSaving || nextIsOpen) return
    forgetTypedSettings()
    onClose()
  }

  async function saveChainSettings(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    if (isSaving || !somethingChanged || someFieldIsWrong) return
    setSaveError("")
    setIsSaving(true)
    try {
      if (!(await saveAccountSettings({ chain_settings: changedSettingsByChain }))) return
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
          <LoadState
            name="the networks"
            loadError={chainLoadError}
            neverLoaded={chains === null}
            skeleton={<Skeleton className="h-11 w-full rounded-full" />}
            onRetry={retryChainList}
          />
          {chains?.length === 0 ? (
            <Empty className="p-4">
              <EmptyHeader>
                <EmptyTitle>No networks are turned on here yet</EmptyTitle>
              </EmptyHeader>
            </Empty>
          ) : null}
          {chains?.map((chain) => (
            <ChainSettingsSection
              key={chain.id}
              chain={chain}
              chainStatus={chainStatuses[chain.id]}
              savedSettings={accountSession.chain_settings[chain.id]}
              typedSettings={typedSettingsByChain[chain.id]}
              onTypedSettingsChange={(changedFields) => changeTypedSettings(chain.id, changedFields)}
              onNetworkChange={(isOn) => changeNetwork(chain, { isOn })}
            />
          ))}
        </div>
        <ErrorAlert id="settings_accepted_coins_message" className="mt-4">
          {saveError}
        </ErrorAlert>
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

function ChainSettingsSection({
  chain,
  chainStatus,
  savedSettings,
  typedSettings,
  onTypedSettingsChange,
  onNetworkChange,
}: {
  chain: ListedChain
  chainStatus: ListedChain["status"] | undefined
  savedSettings: AccountChainSettings | undefined
  typedSettings: TypedChainSettings | undefined
  onTypedSettingsChange(changedFields: TypedChainSettings): void
  onNetworkChange(isOn: boolean): void
}) {
  const isMonero = chain.kind === "monero"
  const problems = typedSettings && describeChainSettingsProblems(typedSettings)
  const { lifetimeMinutesText, underpaymentTolerancePercentText, confirmationsText } = { ...formatSavedTexts(savedSettings), ...typedSettings }
  // Null on a Monero network until the account has a wallet there, which takes no invoices before; empty once turned off.
  const acceptedSymbols = typedSettings?.acceptedSymbols ?? savedSettings?.accepted_assets
  const defaultLifetimeMinutes = chain.default_invoice_lifetime_seconds / secondsPerMinute
  return (
    <section id={`settings_chain_section_${chain.id}`} aria-labelledby={`settings_chain_title_${chain.id}`} className="flex min-w-0 flex-col gap-4">
      <div className="flex min-h-11 items-center gap-2">
        <h3 id={`settings_chain_title_${chain.id}`} className="text-base font-semibold">
          {chain.name}
        </h3>
        {acceptedSymbols?.length && chainStatus ? (
          <Badge data-testid={`settings_chain_status_${chain.id}`} variant="secondary" className={cn(chainStatus === "delayed" && "bg-warning/10 text-warning")}>
            {chainStatus === "delayed" ? "Having trouble" : "Working"}
          </Badge>
        ) : null}
        {acceptedSymbols ? (
          // Its own flex box: Radix puts the switch's hidden form input one width left of where its row starts, which would be
          // off a phone's screen.
          <span className="ml-auto flex">
            <Switch
              id={`settings_chain_switch_${chain.id}`}
              aria-label={`Get paid on ${chain.name}`}
              checked={acceptedSymbols.length > 0}
              onCheckedChange={onNetworkChange}
            />
          </span>
        ) : null}
      </div>
      {isMonero ? <AccountMoneroWalletSettings moneroChainId={chain.id} /> : null}
      {acceptedSymbols?.length === 0 ? (
        <p id={`settings_chain_off_note_${chain.id}`} className="text-sm text-muted-foreground">
          Off. New invoices and links leave {chain.name} out. Those you already made still work.
        </p>
      ) : null}
      {acceptedSymbols?.length ? (
        <>
          <AcceptedCoinPicker
            network={chain}
            isOneOfSeveral
            acceptedSymbols={acceptedSymbols}
            onAcceptedSymbolsChange={(nextSymbols) => onTypedSettingsChange({ acceptedSymbols: nextSymbols })}
          />
          {/* minmax(0, 1fr): a column never grows past half the sheet whatever its input's intrinsic width. */}
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-3">
            <Field data-invalid={Boolean(problems?.lifetimeMinutes) || undefined} className="min-w-0">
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
                aria-invalid={Boolean(problems?.lifetimeMinutes)}
                aria-describedby={problems?.lifetimeMinutes ? `settings_lifetime_minutes_error_${chain.id}` : undefined}
                onChange={(changeEvent) => onTypedSettingsChange({ lifetimeMinutesText: changeEvent.target.value })}
                // React skips onChange while an unreadable field's value stays "".
                onInput={(inputEvent) => onTypedSettingsChange({ lifetimeMinutesIsUnreadable: inputEvent.currentTarget.validity.badInput })}
                className={inputClassName}
              />
            </Field>
            <Field data-invalid={Boolean(problems?.underpaymentTolerancePercent) || undefined} className="min-w-0">
              <FieldLabel htmlFor={`settings_underpayment_tolerance_percent_input_${chain.id}`}>Shortfall, %</FieldLabel>
              <Input
                id={`settings_underpayment_tolerance_percent_input_${chain.id}`}
                type="text"
                inputMode="decimal"
                autoComplete="off"
                placeholder={`Default (${chain.default_underpayment_tolerance_percent})`}
                value={underpaymentTolerancePercentText}
                aria-invalid={Boolean(problems?.underpaymentTolerancePercent)}
                aria-describedby={problems?.underpaymentTolerancePercent ? `settings_underpayment_tolerance_percent_error_${chain.id}` : undefined}
                onChange={(changeEvent) => onTypedSettingsChange({ underpaymentTolerancePercentText: changeEvent.target.value })}
                className={inputClassName}
              />
            </Field>
          </div>
          {problems?.lifetimeMinutes ? <FieldError id={`settings_lifetime_minutes_error_${chain.id}`}>{problems.lifetimeMinutes}</FieldError> : null}
          {problems?.underpaymentTolerancePercent ? <FieldError id={`settings_underpayment_tolerance_percent_error_${chain.id}`}>{problems.underpaymentTolerancePercent}</FieldError> : null}
          {isMonero ? (
            <Field data-invalid={Boolean(problems?.confirmations) || undefined}>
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
                aria-invalid={Boolean(problems?.confirmations)}
                aria-describedby={problems?.confirmations ? `settings_confirmations_error_${chain.id}` : `settings_confirmations_description_${chain.id}`}
                onChange={(changeEvent) => onTypedSettingsChange({ confirmationsText: changeEvent.target.value })}
                onInput={(inputEvent) => onTypedSettingsChange({ confirmationsIsUnreadable: inputEvent.currentTarget.validity.badInput })}
                className={inputClassName}
              />
              {problems?.confirmations ? (
                <FieldError id={`settings_confirmations_error_${chain.id}`}>{problems.confirmations}</FieldError>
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
      ) : null}
      {isMonero && !acceptedSymbols ? <p className="text-sm text-muted-foreground">Set a wallet to take XMR on this network.</p> : null}
    </section>
  )
}
