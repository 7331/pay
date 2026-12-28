// `/`, the one screen that makes a link: the big amount, where the money goes, a note and the accepted coins. Signed in,
// "Options" opens every other invoice option (invoice_options_sheet.tsx), and so does `/?options=1`, where the old
// `/new` goes. "Create link" goes to the new invoice's (or link's) page under the share overlay, so the address bar is
// the link. A wrong value shows under its own field; only an error from the API shows by the button.
import { Plus, SlidersHorizontal, Wallet } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { useEffect, useState, type FormEvent } from "react"
import { useLocation, useNavigate, useSearchParams } from "react-router"
import { toast } from "sonner"

import { PageColumn } from "@/components/page_column"
import { ReceiverAddressField } from "@/components/receiver_address_field"
import { SiteTopBar } from "@/components/site_top_bar"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { FieldError } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import { listChainsForMaker, pickStartingNetworkIds, useChainList } from "@/hooks/use_chain_list"
import { readReceiverAddressForNextInvoice, useNavigateToCreatedInvoice } from "@/hooks/use_created_invoice_share"
import { useNavigateToCreatedPaymentLink } from "@/hooks/use_created_payment_link_share"
import { addressPattern, formatFiatAmount, shortenHexString } from "@/lib/amount_formatting"
import { sessionHasEnded } from "@/lib/api_client"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { describeInvoiceCreationError } from "@/lib/invoice_creation_errors"
import { formatPrice, isMoneyCurrency } from "@/lib/invoice_price"
import { listCoinsAcrossNetworks, listNetworksOfferingSymbol, readNetworkAcceptedSymbols } from "@/lib/maker_networks"
import { cn } from "@/lib/class_names"
import { AcceptedCoinsRow } from "@/pages/invoice_creation/accepted_coins_row"
import { describeAmountUnit, type AmountUnit } from "@/pages/invoice_creation/amount_unit"
import { BigAmountField } from "@/pages/invoice_creation/big_amount_field"
import { createAccountInvoice, createPaymentLink, createPublicInvoice, createSchedule } from "@/pages/invoice_creation/invoice_creation_requests"
import {
  checkInvoiceOptions,
  defaultInvoiceOptions,
  invoiceOptionInputIds,
  readPayerQuantity,
  repeatIntervalChoices,
  summarizeChangedInvoiceOptions,
  type CheckedInvoiceOptions,
  type InvoiceOptionFieldErrors,
  type InvoiceOptionFieldName,
  type InvoiceOptions,
} from "@/pages/invoice_creation/invoice_options"
import { InvoiceOptionsSheet } from "@/pages/invoice_creation/invoice_options_sheet"

const minimumAmountUsd = 1
const quietTextButtonClassName = cn(touchTargetButtonClassName, "px-2 text-muted-foreground hover:text-foreground")

// The amount's own sentence when it can't be sent: empty, not a number in its currency, or below $1.
function describeAmountProblem(amountText: string, amountUnit: AmountUnit, currencyCode: string): string {
  const decimalPattern = new RegExp(`^\\d+(\\.\\d{1,${amountUnit.fractionDigits}})?$`)
  if (!amountText) return "Type an amount, like 12.50."
  if (!decimalPattern.test(amountText) || Number(amountText) <= 0) return "That's not an amount: a number above zero, like 12.50."
  if (currencyCode === "USD" && Number(amountText) < minimumAmountUsd) return `The smallest invoice is $${minimumAmountUsd}.`
  return ""
}

const maximumNoteLength = 500

// A new form whenever an account is left (signed out, or another one signed in): nothing typed for one account, its
// receiver above all, goes into the next one's link. A visitor who signs in keeps what they typed.
export function InvoiceCreationPage() {
  const username = useAccountSession().accountSession?.username ?? null
  const [formOwner, setFormOwner] = useState({ username, formNumber: 0 })
  if (formOwner.username !== username) {
    setFormOwner({ username, formNumber: formOwner.username === null ? formOwner.formNumber : formOwner.formNumber + 1 })
  }
  return <InvoiceCreationForm key={formOwner.formNumber} />
}

function InvoiceCreationForm() {
  const { accountSession, refreshAccountSession, setSignUpPayoutAddressSuggestion } = useAccountSession()
  const { chains: listedChains, chainLoadError } = useChainList()
  const makerChains = listChainsForMaker(listedChains, accountSession)
  const pageLocation = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const [invoiceOptions, setInvoiceOptions] = useState<InvoiceOptions>(defaultInvoiceOptions)
  const [amountText, setAmountText] = useState("5")
  // null until typed: the last link's receiver after "Make another", else signed in the payout address, signed out
  // empty.
  const [typedReceiverAddress, setTypedReceiverAddress] = useState<string | null>(null)
  const [receiverAddressIsBeingChanged, setReceiverAddressIsBeingChanged] = useState(false)
  const [noteText, setNoteText] = useState("")
  const [noteError, setNoteError] = useState("")
  const [noteFieldIsShown, setNoteFieldIsShown] = useState(false)
  // null until the maker taps a network: every EVM network (the payer picks one).
  const [pickedNetworkIds, setPickedNetworkIds] = useState<string[] | null>(null)
  // The one network of a coin-priced link, once picked; kept apart, so going back to dollars has every network again.
  const [coinPriceNetworkId, setCoinPriceNetworkId] = useState<string | null>(null)
  // The coins the maker ticked, by network id; a network without an entry starts from its saved or default coins.
  const [pickedSymbolsByNetworkId, setPickedSymbolsByNetworkId] = useState<Record<string, string[]>>({})
  const [optionsSheetIsOpen, setOptionsSheetIsOpen] = useState(false)
  // `/?options=1` (where the old `/new` goes) opens the options while signed in; signed out there are none.
  const optionsSheetIsShown = optionsSheetIsOpen || (searchParams.get("options") === "1" && accountSession !== null)
  const [amountError, setAmountError] = useState("")
  const [receiverAddressError, setReceiverAddressError] = useState("")
  const [optionFieldErrors, setOptionFieldErrors] = useState<InvoiceOptionFieldErrors>({})
  const [formError, setFormError] = useState("")
  const [isCreating, setIsCreating] = useState(false)
  const navigateToCreatedInvoice = useNavigateToCreatedInvoice()
  const navigateToCreatedPaymentLink = useNavigateToCreatedPaymentLink()
  const navigate = useNavigate()

  const pickedNetworkIdsStillOffered = pickedNetworkIds?.filter((networkId) => makerChains?.some((chain) => chain.id === networkId)) ?? []
  const selectedNetworkIds = pickedNetworkIdsStillOffered.length > 0 ? pickedNetworkIdsStillOffered : pickStartingNetworkIds(makerChains)
  const selectedNetworks = (makerChains ?? []).filter((chain) => selectedNetworkIds.includes(chain.id))
  // An XMR link pays the account's Monero wallet from Settings; the server ignores a receiver address for it. Monero is
  // one network on its own, never mixed with the EVM ones.
  const paysMoneroWallet = selectedNetworks[0]?.kind === "monero"
  const networkCoins = listCoinsAcrossNetworks(selectedNetworks)
  // Signed out, the options don't apply: the public invoice is in USD.
  const effectiveOptions = accountSession ? invoiceOptions : defaultInvoiceOptions
  const currencyIsCoin = !isMoneyCurrency(effectiveOptions.currencyCode)
  const amountUnit = describeAmountUnit(effectiveOptions.currencyCode, networkCoins)
  // Coin-denominated amounts name one network; fiat amounts let the payer choose among networks.
  const coinPriceNetwork =
    listNetworksOfferingSymbol(makerChains ?? [], effectiveOptions.currencyCode).find((network) => network.id === coinPriceNetworkId) ??
    listNetworksOfferingSymbol(selectedNetworks, effectiveOptions.currencyCode).at(0)
  const acceptingNetworks = currencyIsCoin ? (coinPriceNetwork ? [coinPriceNetwork] : []) : selectedNetworks
  // Each network keeps its own ticks: USDC can be accepted on Polygon alone. A coin-priced link is that coin everywhere.
  const acceptedSymbolsByNetworkId: Record<string, string[]> = Object.fromEntries(
    acceptingNetworks.map((network) => [
      network.id,
      currencyIsCoin ? [effectiveOptions.currencyCode] : readNetworkAcceptedSymbols(network, pickedSymbolsByNetworkId, accountSession),
    ]),
  )
  const receiverAddress =
    typedReceiverAddress ??
    readReceiverAddressForNextInvoice(pageLocation.state, accountSession?.username ?? null) ??
    accountSession?.payout_address ??
    ""
  const receiverAddressIsValid = paysMoneroWallet || addressPattern.test(receiverAddress.trim())
  const receiverAddressIsPayoutAddress =
    accountSession !== null && receiverAddress.trim().toLowerCase() === accountSession.payout_address.toLowerCase()
  const showsShortPayoutAddress = receiverAddressIsPayoutAddress && !receiverAddressIsBeingChanged && !receiverAddressError
  const payerQuantity = accountSession ? readPayerQuantity(invoiceOptions.payerQuantityText) : 1
  const changedOptionWords = accountSession ? summarizeChangedInvoiceOptions(invoiceOptions) : []

  // Signing up from here prefills the payout address with the receiver a signed-out visitor typed.
  const signUpPayoutAddress = accountSession === null && receiverAddressIsValid ? receiverAddress.trim() : ""
  useEffect(() => {
    setSignUpPayoutAddressSuggestion(signUpPayoutAddress)
  }, [signUpPayoutAddress, setSignUpPayoutAddressSuggestion])

  function changeOptionsSheetIsOpen(nextIsOpen: boolean) {
    setOptionsSheetIsOpen(nextIsOpen)
    if (!nextIsOpen && searchParams.has("options")) setSearchParams({}, { replace: true, state: pageLocation.state })
  }

  function changeInvoiceOptions(changedOptions: Partial<InvoiceOptions>) {
    // The currency can make a quantity wrong.
    if (changedOptions.currencyCode !== undefined && changedOptions.currencyCode !== invoiceOptions.currencyCode) clearOptionFieldError("payerQuantity")
    setInvoiceOptions((currentOptions) => ({ ...currentOptions, ...changedOptions }))
    setFormError("")
  }

  // A network ticked or unticked in the Accept sheet. Every network keeps its own coin ticks (a network that comes back
  // has them still), so nothing is merged or widened here.
  function changeSelectedNetworkIds(nextNetworkIds: string[]) {
    setFormError("")
    const nextNetworks = (makerChains ?? []).filter((chain) => nextNetworkIds.includes(chain.id))
    const [nextCoinPriceNetwork] = currencyIsCoin ? listNetworksOfferingSymbol(nextNetworks, effectiveOptions.currencyCode) : []
    if (nextCoinPriceNetwork) {
      setCoinPriceNetworkId(nextCoinPriceNetwork.id)
      return
    }
    setPickedNetworkIds(nextNetworkIds)
    // A coin currency the new networks don't list goes back to dollars.
    if (currencyIsCoin) changeInvoiceOptions({ currencyCode: defaultInvoiceOptions.currencyCode })
  }

  function changeNetworkAcceptedSymbols(networkId: string, nextSymbols: string[]) {
    setPickedSymbolsByNetworkId((currentSymbols) => ({ ...currentSymbols, [networkId]: nextSymbols }))
    setFormError("")
  }

  function clearOptionFieldError(fieldName: InvoiceOptionFieldName) {
    setOptionFieldErrors((currentErrors) => (currentErrors[fieldName] ? { ...currentErrors, [fieldName]: undefined } : currentErrors))
    setFormError("")
  }

  // Opens the options at the first wrong one, once the sheet's fields are on screen.
  function revealOptionFieldErrors(fieldErrors: InvoiceOptionFieldErrors) {
    setOptionFieldErrors(fieldErrors)
    setOptionsSheetIsOpen(true)
    const firstWrongFieldName = (Object.keys(invoiceOptionInputIds) as InvoiceOptionFieldName[]).find((fieldName) => fieldErrors[fieldName])
    if (!firstWrongFieldName) return
    window.setTimeout(() => {
      const fieldElement = document.getElementById(invoiceOptionInputIds[firstWrongFieldName])
      fieldElement?.scrollIntoView({ block: "center" })
      fieldElement?.focus({ preventScroll: true })
    }, 300)
  }

  async function submitInvoice(submitEvent: FormEvent) {
    submitEvent.preventDefault()
    const normalizedAmount = amountText.trim()
    const trimmedReceiverAddress = receiverAddress.trim()
    const nextAmountError = describeAmountProblem(normalizedAmount, amountUnit, effectiveOptions.currencyCode)
    let nextReceiverAddressError = ""
    if (paysMoneroWallet) nextReceiverAddressError = ""
    else if (!trimmedReceiverAddress) nextReceiverAddressError = "Paste your wallet address: where should the money go?"
    else if (!receiverAddressIsValid) nextReceiverAddressError = "That's not a full address: 0x and then 40 letters and digits (0-9, a-f)."
    setAmountError(nextAmountError)
    setReceiverAddressError(nextReceiverAddressError)
    // Counted as the API counts, in code points: an emoji is one.
    const nextNoteError = [...noteText.trim()].length > maximumNoteLength ? `The note is too long: at most ${maximumNoteLength} characters.` : ""
    setNoteError(nextNoteError)
    setFormError("")
    if (nextAmountError || nextReceiverAddressError || nextNoteError || acceptingNetworks.length === 0) return

    let checkedOptions: CheckedInvoiceOptions | null = null
    if (accountSession) {
      const optionCheck = checkInvoiceOptions(invoiceOptions)
      if (!optionCheck.checkedOptions) {
        revealOptionFieldErrors(optionCheck.fieldErrors)
        return
      }
      checkedOptions = optionCheck.checkedOptions
    }
    setOptionFieldErrors({})
    setIsCreating(true)
    try {
      // The page unmounts on the way, so isCreating stays set: no second tap in between.
      const invoiceRequest = {
        amount: normalizedAmount,
        currencyCode: effectiveOptions.currencyCode,
        acceptedSymbolsByNetworkId,
        receiverAddress: paysMoneroWallet ? undefined : trimmedReceiverAddress,
        noteText: noteText.trim(),
      }
      if (!checkedOptions) {
        const createdInvoice = await createPublicInvoice(invoiceRequest)
        await navigateToCreatedInvoice(createdInvoice, {
          amountText: formatFiatAmount(normalizedAmount, "USD"),
          noteText: invoiceRequest.noteText,
          receiverAddress: trimmedReceiverAddress,
        })
      } else if (checkedOptions.repeatInterval) {
        await createSchedule(invoiceRequest, checkedOptions)
        toast.success("Repeating invoice set up. The first one comes within a minute.")
        await navigate("/activity#schedules")
      } else if (checkedOptions.payerQuantity > 1) {
        const createdPaymentLink = await createPaymentLink(invoiceRequest, checkedOptions)
        await navigateToCreatedPaymentLink(createdPaymentLink, {
          amountText: `${formatPrice(createdPaymentLink.price) ?? ""} × ${checkedOptions.payerQuantity}`,
          noteText: invoiceRequest.noteText,
        })
      } else {
        const createdInvoice = await createAccountInvoice(invoiceRequest, checkedOptions)
        await navigateToCreatedInvoice(createdInvoice, {
          amountText: formatPrice(createdInvoice.price) ?? "",
          noteText: invoiceRequest.noteText,
          // An XMR invoice's destination is the Monero wallet, never an EVM receiver "Make another" could prefill.
          receiverAddress: paysMoneroWallet ? "" : createdInvoice.destination_address,
        })
      }
      // Signed in, the ticked coins of a money-priced link are now the account's starting coins.
      if (accountSession) void refreshAccountSession()
    } catch (createError) {
      if (sessionHasEnded(createError)) await refreshAccountSession()
      setFormError(
        describeInvoiceCreationError(createError, { amountText: normalizedAmount, currencyCode: effectiveOptions.currencyCode }),
      )
      setIsCreating(false)
    }
  }

  const repeatLabel = accountSession ? repeatIntervalChoices.find((choice) => choice.value && choice.value === invoiceOptions.repeatInterval)?.label : undefined
  let createButtonText = "Create link"
  if (repeatLabel) createButtonText = `Create ${repeatLabel.toLowerCase()} invoice`
  else if (payerQuantity !== null && payerQuantity > 1) createButtonText = `Create link for ${payerQuantity}`

  return (
    <form onSubmit={submitInvoice} noValidate className="contents">
      <PageColumn
        topBar={<SiteTopBar />}
        footer={
          <>
            {formError || chainLoadError ? (
              <Alert id="form_message_area" variant="destructive">
                <AlertDescription>{formError || `Can't load the coins: ${chainLoadError}`}</AlertDescription>
              </Alert>
            ) : null}
            <Button id="create_button" type="submit" className={cn(primaryActionButtonClassName, "w-full")} disabled={isCreating || acceptingNetworks.length === 0}>
              {isCreating ? <Spinner /> : null}
              {isCreating ? "Creating link…" : createButtonText}
            </Button>
          </>
        }
      >
        <BigAmountField
          amountText={amountText}
          amountUnit={amountUnit}
          amountError={amountError}
          onAmountTextChange={(nextAmountText) => {
            setAmountText(nextAmountText)
            setFormError("")
          }}
          onAmountErrorChange={setAmountError}
        />

        <div className="mt-6 flex flex-col gap-3">
          {paysMoneroWallet ? (
            <p id="monero_receiver_line" className="flex min-h-12 items-center gap-3 rounded-xl border border-input px-3.5 text-[15px] text-muted-foreground">
              <Wallet aria-hidden="true" className="size-5 shrink-0" />
              Paid to your Monero wallet from Settings
            </p>
          ) : showsShortPayoutAddress && accountSession ? (
            <button
              id="change_receiver_address_button"
              type="button"
              aria-label={`Get paid at your payout address ${accountSession.payout_address}. Change it for this link`}
              onClick={() => {
                setReceiverAddressIsBeingChanged(true)
                setTypedReceiverAddress(receiverAddress)
              }}
              className={cn(
                "flex min-h-12 w-full items-center gap-3 rounded-xl border border-input px-3.5 text-left text-[15px] outline-none",
                "transition-colors hover:bg-muted/60 focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
              )}
            >
              <Wallet aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate font-mono">{shortenHexString(accountSession.payout_address, 6)}</span>
              <span aria-hidden="true" className="shrink-0 text-muted-foreground">
                Change
              </span>
            </button>
          ) : (
            <ReceiverAddressField
              inputId="receiver_address_input"
              errorId="receiver_address_error"
              pasteButtonId="paste_receiver_address_button"
              label="Get paid at"
              labelIsHidden
              focusesOnMount={receiverAddressIsBeingChanged}
              placeholder="0x… your wallet address"
              addressText={receiverAddress}
              errorText={receiverAddressError}
              onAddressTextChange={(nextReceiverAddress) => {
                setTypedReceiverAddress(nextReceiverAddress)
                setFormError("")
              }}
              onErrorTextChange={setReceiverAddressError}
            />
          )}
          <AcceptedCoinsRow
            makerNetworks={makerChains}
            selectedNetworks={currencyIsCoin ? acceptingNetworks : selectedNetworks}
            acceptingNetworks={acceptingNetworks}
            onSelectedNetworkIdsChange={changeSelectedNetworkIds}
            acceptedSymbolsByNetworkId={acceptedSymbolsByNetworkId}
            onNetworkAcceptedSymbolsChange={changeNetworkAcceptedSymbols}
            lockedToSymbol={currencyIsCoin ? effectiveOptions.currencyCode : null}
          />
          <AnimatePresence initial={false}>
            {noteFieldIsShown && receiverAddressIsValid ? (
              // The height animation needs overflow hidden; 6 px of padding, taken back by negative margins, leaves room
              // for the field's border and 3 px focus ring inside the clip, so neither is cut.
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0 }}
                transition={{ type: "spring", visualDuration: 0.35, bounce: 0 }}
                className="-m-1.5 overflow-hidden"
              >
                <div className="p-1.5">
                  <Input
                    id="note_input"
                    aria-label="Note for the payer"
                    aria-invalid={Boolean(noteError) || undefined}
                    aria-describedby={noteError ? "note_error" : undefined}
                    autoComplete="off"
                    autoFocus
                    placeholder="e.g. Logo design, invoice 14"
                    value={noteText}
                    onChange={(changeEvent) => {
                      setNoteText(changeEvent.target.value)
                      setNoteError("")
                    }}
                    className="h-12 rounded-xl px-3.5 text-base"
                  />
                  <FieldError id="note_error" className="mt-2">
                    {noteError}
                  </FieldError>
                </div>
              </motion.div>
            ) : null}
          </AnimatePresence>
          {/* The quiet line: "+ Add a note" once the address is valid, "Options" signed in. */}
          <div className="-mx-2 flex min-h-11 items-center justify-between gap-2">
            {receiverAddressIsValid && !noteFieldIsShown ? (
              <Button id="add_note_button" type="button" variant="ghost" className={quietTextButtonClassName} onClick={() => setNoteFieldIsShown(true)}>
                <Plus /> Add a note
              </Button>
            ) : (
              <span />
            )}
            {accountSession ? (
              <Button
                id="invoice_options_button"
                type="button"
                variant="ghost"
                className={cn(
                  quietTextButtonClassName,
                  "min-w-0",
                  Object.values(optionFieldErrors).some(Boolean) && "text-destructive hover:text-destructive",
                )}
                onClick={() => setOptionsSheetIsOpen(true)}
              >
                <SlidersHorizontal />
                <span className="truncate">{changedOptionWords.length > 0 ? `Options: ${changedOptionWords.join(", ")}` : "Options"}</span>
              </Button>
            ) : null}
          </div>
        </div>
        {accountSession ? (
          <InvoiceOptionsSheet
            isOpen={optionsSheetIsShown}
            onOpenChange={changeOptionsSheetIsOpen}
            options={invoiceOptions}
            onOptionsChange={changeInvoiceOptions}
            fieldErrors={optionFieldErrors}
            onFieldErrorClear={clearOptionFieldError}
            coins={networkCoins}
          />
        ) : null}
      </PageColumn>
    </form>
  )
}
