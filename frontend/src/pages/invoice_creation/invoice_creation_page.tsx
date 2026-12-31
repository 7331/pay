// `/`, the one screen that makes a link: the big amount, where the money goes, a note and the accepted coins. Signed in,
// "Options" opens every other invoice option (invoice_options_sheet.tsx), and so does `/?options=1`, where the old
// `/new` goes. "Create link" goes to the new invoice's (or link's) page under the share overlay, so the address bar is
// the link. A wrong value shows under its own field; only an error from the API shows by the button.
import { Plus, SlidersHorizontal, Wallet } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { type FormEvent, useEffect, useState } from "react"
import { useLocation, useNavigate, useSearchParams } from "react-router"
import { toast } from "sonner"

import { ErrorAlert } from "@/components/error_alert"
import { LoadState } from "@/components/load_state"
import { PageColumn } from "@/components/page_column"
import { ReceiverAddressField } from "@/components/receiver_address_field"
import { SiteTopBar } from "@/components/site_top_bar"
import { Button } from "@/components/ui/button"
import { FieldError } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { useAccountSession } from "@/hooks/use_account_session"
import {
  listChainsForMaker,
  listCoinsAcrossNetworks,
  listNetworksOfferingSymbol,
  pickStartingNetworks,
  readNetworkAcceptedSymbols,
  useChainList,
} from "@/hooks/use_chain_list"
import { readReceiverAddressForNextInvoice, useNavigateToCreatedLink } from "@/hooks/use_created_invoice_share"
import { addressPattern, shortenMiddle } from "@/lib/amount_formatting"
import type { ListedChain } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { isMoneyCurrency } from "@/lib/invoice_price"
import { AcceptedCoinsRow } from "@/pages/invoice_creation/accepted_coins_row"
import { BigAmountField } from "@/pages/invoice_creation/big_amount_field"
import {
  createAccountInvoice,
  createPaymentLink,
  createPublicInvoice,
  createSchedule,
  describeInvoiceCreationError,
} from "@/pages/invoice_creation/invoice_creation_requests"
import {
  type AmountUnit,
  type CheckedInvoiceOptions,
  checkInvoiceOptions,
  defaultInvoiceOptions,
  describeAmountUnit,
  type InvoiceOptionFieldErrors,
  type InvoiceOptionFieldName,
  invoiceOptionInputIds,
  type InvoiceOptions,
  readPayerQuantity,
  repeatIntervalChoices,
  summarizeChangedInvoiceOptions,
} from "@/pages/invoice_creation/invoice_options"
import { InvoiceOptionsSheet } from "@/pages/invoice_creation/invoice_options_sheet"

const minimumAmountUsd = 1
const quietTextButtonClassName = cn(touchTargetButtonClassName, "px-2 text-muted-foreground hover:text-foreground")

// The amount's own sentence when it can't be sent: empty, not a number in its currency, or below $1.
function describeAmountProblem(amountText: string, amountUnit: AmountUnit, currencyCode: string): string {
  if (!amountText) return "Type an amount, like 12.50."
  const decimalPattern = new RegExp(`^\\d+(\\.\\d{1,${amountUnit.fractionDigits}})?$`)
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
  const { accountSession, refreshAccountSession, refreshSessionIfEnded, setSignUpPayoutAddressSuggestion } = useAccountSession()
  const { chains: listedChains, chainLoadError, retryChainList } = useChainList()
  const makerNetworks = listChainsForMaker(listedChains, accountSession)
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
  const navigateToCreatedLink = useNavigateToCreatedLink()
  const navigate = useNavigate()

  const pickedNetworks = makerNetworks?.filter((network) => pickedNetworkIds?.includes(network.id))
  const selectedNetworks = pickedNetworks?.length ? pickedNetworks : makerNetworks && pickStartingNetworks(makerNetworks)
  const networkCoins = selectedNetworks && listCoinsAcrossNetworks(selectedNetworks)
  // Signed out, the options don't apply: the public invoice is in USD.
  const effectiveOptions = accountSession ? invoiceOptions : defaultInvoiceOptions
  const currencyIsCoin = !isMoneyCurrency(effectiveOptions.currencyCode)
  const amountUnit = describeAmountUnit(effectiveOptions.currencyCode, networkCoins)
  // Coin-denominated amounts name one network; fiat amounts let the payer choose among networks.
  let invoiceNetworks = selectedNetworks
  if (currencyIsCoin && makerNetworks && selectedNetworks) {
    const coinPriceNetwork = listNetworksOfferingSymbol(makerNetworks, effectiveOptions.currencyCode).find((network) => network.id === coinPriceNetworkId)
    invoiceNetworks = coinPriceNetwork ? [coinPriceNetwork] : listNetworksOfferingSymbol(selectedNetworks, effectiveOptions.currencyCode).slice(0, 1)
  }
  // Keep the coins with their network. A maker can accept USDC on Polygon alone.
  const acceptingNetworks = invoiceNetworks?.map((network) => ({
    network,
    symbols: currencyIsCoin ? [effectiveOptions.currencyCode] : readNetworkAcceptedSymbols(network, { pickedSymbolsByNetworkId, accountSession }),
  }))
  const paysMoneroWallet = invoiceNetworks?.[0]?.kind === "monero"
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
  function changeSelectedNetworks(nextNetworks: ListedChain[]) {
    setFormError("")
    if (currencyIsCoin) {
      const [nextCoinPriceNetwork] = listNetworksOfferingSymbol(nextNetworks, effectiveOptions.currencyCode)
      if (nextCoinPriceNetwork) {
        setCoinPriceNetworkId(nextCoinPriceNetwork.id)
        return
      }
      changeInvoiceOptions({ currencyCode: defaultInvoiceOptions.currencyCode })
    }
    setPickedNetworkIds(nextNetworks.map((network) => network.id))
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
    if (isCreating || !acceptingNetworks?.length) return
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
    if (nextAmountError || nextReceiverAddressError || nextNoteError) return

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
        acceptedSymbolsByNetworkId: Object.fromEntries(acceptingNetworks.map(({ network, symbols }) => [network.id, symbols])),
        receiverAddress: paysMoneroWallet ? undefined : trimmedReceiverAddress,
        noteText: noteText.trim(),
      }
      if (!checkedOptions) {
        await navigateToCreatedLink(await createPublicInvoice(invoiceRequest), trimmedReceiverAddress)
      } else if (checkedOptions.repeatInterval) {
        await createSchedule(invoiceRequest, checkedOptions)
        toast.success("Repeating invoice set up. The first one comes within a minute.")
        await navigate("/activity#schedules")
      } else if (checkedOptions.payerQuantity > 1) {
        const createdPaymentLink = await createPaymentLink(invoiceRequest, checkedOptions)
        await navigateToCreatedLink(createdPaymentLink, createdPaymentLink.destination_address)
      } else {
        const createdInvoice = await createAccountInvoice(invoiceRequest, checkedOptions)
        // An XMR invoice's destination is the Monero wallet, never an EVM receiver "Make another" could prefill.
        await navigateToCreatedLink(createdInvoice, paysMoneroWallet ? "" : createdInvoice.destination_address)
      }
      // Signed in, the ticked coins of a money-priced link are now the account's starting coins.
      if (accountSession) void refreshAccountSession()
    } catch (createError) {
      await refreshSessionIfEnded(createError)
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

  function renderCoinChoices() {
    if (!makerNetworks || !acceptingNetworks) {
      return (
        <LoadState
          name="the coins"
          loadError={chainLoadError}
          neverLoaded
          onRetry={retryChainList}
          skeleton={<Skeleton className="h-12 w-full rounded-xl" />}
        />
      )
    }
    if (listedChains?.length === 0) return <ErrorAlert id="no_networks_message">No networks are turned on here yet, so no one can be paid.</ErrorAlert>
    if (makerNetworks.length === 0 && accountSession) {
      return <ErrorAlert id="networks_turned_off_message">You turned every network off. Turn one on in Settings, under Coins and networks.</ErrorAlert>
    }
    if (acceptingNetworks.length === 0) return <ErrorAlert>No network is available for this invoice.</ErrorAlert>
    return (
      <AcceptedCoinsRow
        makerNetworks={makerNetworks}
        acceptingNetworks={acceptingNetworks}
        onSelectedNetworksChange={changeSelectedNetworks}
        onNetworkAcceptedSymbolsChange={changeNetworkAcceptedSymbols}
        lockedToSymbol={currencyIsCoin ? effectiveOptions.currencyCode : null}
      />
    )
  }

  return (
    <form onSubmit={submitInvoice} noValidate className="contents">
      <PageColumn
        topBar={<SiteTopBar />}
        footer={
          <>
            <ErrorAlert id="form_message_area">{formError}</ErrorAlert>
            <Button id="create_button" type="submit" className={cn(primaryActionButtonClassName, "w-full")} disabled={isCreating || !acceptingNetworks?.length}>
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
              <span className="min-w-0 flex-1 truncate font-mono">{shortenMiddle(accountSession.payout_address, { keptAtStart: 8, keptAtEnd: 6 })}</span>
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
          {renderCoinChoices()}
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
            {accountSession && networkCoins ? (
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
        {accountSession && networkCoins ? (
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
