// `/l/:payment_link_id`, a quantity link's payer page: up to N payers, each with an invoice of their own. A tap selects a
// coin; "Pay 2.00 USDC on Polygon" takes a slot and goes on to that invoice's send screen, the tap being the payer's
// confirmation of coin and network there too. Viewing the page takes nothing, so a bot reading links holds no slot.
import { ArrowLeft, ArrowRight, RefreshCw } from "lucide-react"
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react"
import { Link, useLocation, useNavigate, useParams } from "react-router"

import { CoinChoiceRows } from "@/components/coin_choice_rows"
import { CoinNetworkPayFooter } from "@/components/coin_network_pay_footer"
import { InterfaceLabelsContext } from "@/lib/interface_labels_context"
import { PageColumn } from "@/components/page_column"
import { PaymentTrustLine } from "@/components/payment_trust_line"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { buildInvoicePagePath, readPaymentLinkTakenInvoiceId } from "@/hooks/use_created_invoice_share"
import type { PageLoadError } from "@/hooks/use_invoice_polling"
import { usePayerDocumentLanguage } from "@/hooks/use_payer_document_language"
import { fetchApiJson, findApiError } from "@/lib/api_client"
import type { PaymentOption, PublicInvoice, PublicPaymentLink } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { describePayerError } from "@/lib/payer_errors"
import { readPayerStrings } from "@/lib/payer_language"
import { buildCoinNetworkConfirmationKey, rememberCoinNetworkConfirmation } from "@/lib/payer_session_storage"
import { buildPaymentOptionKey, groupPaymentOptionsByCoin } from "@/lib/payment_options"
import { CreatorShareLayer } from "@/pages/invoice_payment/creator_share_layer"
import { useInvoiceMakerView } from "@/pages/invoice_payment/invoice_maker_view_context"
import { FiatAmountHero, FirstLoadScreen, InvoiceStatusHeading, InvoiceTopBar } from "@/pages/invoice_payment/invoice_screen_parts"

const loadRetryMilliseconds = 3000

// Codes that mean the link changed under the payer: show its fresh state rather than an error line.
const slotGoneCodes = new Set(["sold_out", "payment_link_closed"])

function publicPaymentLinkApiPath(paymentLinkId: string, suffix = ""): string {
  return `/api/v1/public/payment-links/${encodeURIComponent(paymentLinkId)}${suffix}`
}

// main.tsx loads this route through Promise.all beside the payer language, which knip does not follow.
/** @public */
export function PaymentLinkPage() {
  usePayerDocumentLanguage()
  const { paymentLinkId = "" } = useParams()
  return (
    <CreatorShareLayer accountApiPath={`/api/v1/payment-links/${encodeURIComponent(paymentLinkId)}`}>
      <InterfaceLabelsContext value={readPayerStrings().interfaceLabels}>
        <PaymentLinkScreens key={paymentLinkId} paymentLinkId={paymentLinkId} />
      </InterfaceLabelsContext>
    </CreatorShareLayer>
  )
}

function PaymentLinkScreens({ paymentLinkId }: { paymentLinkId: string }) {
  const pageLocation = useLocation()
  const navigate = useNavigate()
  const { viewerMadeThisInvoice: viewerMadeThisLink } = useInvoiceMakerView()
  const takenInvoiceId = readPaymentLinkTakenInvoiceId(pageLocation.state)
  const [paymentLink, setPaymentLink] = useState<PublicPaymentLink | null>(null)
  const [loadError, setLoadError] = useState<PageLoadError | null>(null)
  // The picked (network, coin) pair's key; null until a tap.
  const [selectedOptionKey, setSelectedOptionKey] = useState<string | null>(null)
  const [isCommitting, setIsCommitting] = useState(false)
  const [isReloading, setIsReloading] = useState(false)
  const [commitErrorMessage, setCommitErrorMessage] = useState("")
  const latestRead = useRef(0)
  const payerStrings = readPayerStrings()

  // An older read can still say a slot is open after a newer one reported the link sold out.
  const loadPaymentLink = useCallback(() => {
    const readNumber = ++latestRead.current
    return fetchApiJson<PublicPaymentLink>(publicPaymentLinkApiPath(paymentLinkId)).then(
      (loadedPaymentLink) => {
        if (readNumber !== latestRead.current) return
        setPaymentLink(loadedPaymentLink)
        setLoadError(null)
      },
      (readError: unknown) => {
        if (readNumber !== latestRead.current) return
        const httpStatus = findApiError(readError)?.httpStatus
        const linkIsDead = httpStatus === 400 || httpStatus === 404
        setLoadError({ linkIsDead, message: linkIsDead ? readPayerStrings().checkYouHaveTheWholeLink : describePayerError(readError) })
      },
    )
  }, [paymentLinkId])
  useEffect(() => {
    void loadPaymentLink()
  }, [loadPaymentLink])
  // A failed first load that isn't the link's fault is asked again until it works.
  useEffect(() => {
    if (paymentLink || !loadError || loadError.linkIsDead) return
    const retryTimer = window.setTimeout(() => void loadPaymentLink(), loadRetryMilliseconds)
    return () => window.clearTimeout(retryTimer)
  }, [paymentLink, loadError, loadPaymentLink])

  async function reloadPaymentLink() {
    setIsReloading(true)
    await loadPaymentLink()
    setIsReloading(false)
  }

  async function payWithOption({ asset, chain }: PaymentOption) {
    setIsCommitting(true)
    setCommitErrorMessage("")
    try {
      const payerInvoice = await fetchApiJson<PublicInvoice>(publicPaymentLinkApiPath(paymentLinkId, "/invoices"), {
        method: "POST",
        // This tap alone takes the slot, and names the exact pair.
        body: { asset_symbol: asset.symbol, chain_id: chain.id },
      })
      // This tap confirmed the coin and network: the invoice opens on its send screen, not on the same question again.
      const confirmationKey = buildCoinNetworkConfirmationKey(payerInvoice)
      if (confirmationKey !== null) rememberCoinNetworkConfirmation(confirmationKey)
      // Back from the invoice comes here and offers it again, rather than a second slot.
      await navigate(pageLocation.pathname, { replace: true, state: { paymentLinkTakenInvoiceId: payerInvoice.id } })
      await navigate(buildInvoicePagePath(payerInvoice.id))
    } catch (takeSlotError) {
      const errorCode = findApiError(takeSlotError)?.code
      if (errorCode && slotGoneCodes.has(errorCode)) {
        setSelectedOptionKey(null)
        await loadPaymentLink()
      } else setCommitErrorMessage(describePayerError(takeSlotError))
      setIsCommitting(false)
    }
  }

  if (!paymentLink) {
    return (
      <FirstLoadScreen loadError={loadError} testId="payment_link_status">
        <Skeleton className="mt-6 h-16 w-full rounded-2xl" />
        <Skeleton className="h-16 w-full rounded-2xl" />
      </FirstLoadScreen>
    )
  }

  const topBar = <InvoiceTopBar />

  if (takenInvoiceId && !viewerMadeThisLink) {
    return (
      <PageColumn
        topBar={topBar}
        footer={
          <>
            <Button id="payment_link_continue_button" asChild className={cn(primaryActionButtonClassName, "w-full")}>
              <Link to={buildInvoicePagePath(takenInvoiceId)}>
                {payerStrings.goToYourInvoice} <ArrowRight />
              </Link>
            </Button>
            <Button
              id="payment_link_start_over_button"
              variant="ghost"
              className={cn(touchTargetButtonClassName, "w-full")}
              onClick={() => void navigate(pageLocation.pathname, { replace: true, state: null })}
            >
              <ArrowLeft /> {payerStrings.startOver}
            </Button>
          </>
        }
      >
        <PaymentLinkAmountHero paymentLink={paymentLink} />
        <section className="flex flex-col items-center gap-2 text-center">
          <InvoiceStatusHeading testId="payment_link_status" title={payerStrings.youStartedPaying} />
          <p className="text-[15px] text-muted-foreground">{payerStrings.yourInvoiceIsWaiting}</p>
        </section>
      </PageColumn>
    )
  }

  if (paymentLink.status !== "open") {
    const closedScreenCopy = {
      all_taken: { title: payerStrings.allTakenForNow, line: payerStrings.allTakenForNowLine },
      sold_out: { title: payerStrings.soldOut, line: payerStrings.noneLeft },
      closed: { title: payerStrings.linkClosed, line: payerStrings.linkClosedLine },
    }[paymentLink.status]
    return (
      <PageColumn
        topBar={topBar}
        footer={
          paymentLink.status === "all_taken" ? (
            <>
              {loadError ? (
                <p id="payment_link_check_again_error" role="alert" className="text-center text-sm text-destructive">
                  {loadError.message}
                </p>
              ) : null}
              <Button id="payment_link_check_again_button" variant="secondary" className={cn(primaryActionButtonClassName, "w-full")} disabled={isReloading} onClick={() => void reloadPaymentLink()}>
                {isReloading ? <Spinner /> : <RefreshCw />} {payerStrings.checkAgain}
              </Button>
            </>
          ) : undefined
        }
      >
        <PaymentLinkAmountHero paymentLink={paymentLink} />
        <section className="flex flex-col items-center gap-2 text-center">
          <InvoiceStatusHeading testId="payment_link_status" title={closedScreenCopy.title} />
          <p className="text-[15px] text-muted-foreground">{closedScreenCopy.line}</p>
        </section>
      </PageColumn>
    )
  }

  const paymentOptions = groupPaymentOptionsByCoin(paymentLink.payment_options)
  // Every network it offers is switched off here.
  if (paymentOptions.length === 0) {
    return (
      <PageColumn topBar={topBar}>
        <PaymentLinkAmountHero paymentLink={paymentLink} />
        <section className="flex flex-col items-center gap-2 text-center">
          <InvoiceStatusHeading testId="payment_link_status" title={payerStrings.statusNetworkOff} />
          <p className="text-[15px] text-muted-foreground">{payerStrings.networkOffDontSend}</p>
        </section>
      </PageColumn>
    )
  }
  const selectedPaymentOption = paymentOptions.find((option) => buildPaymentOptionKey(option) === selectedOptionKey) ?? null
  const trustOption = selectedPaymentOption ?? paymentOptions[0]
  return (
    <PageColumn
      topBar={topBar}
      footer={
        selectedPaymentOption ? (
          <CoinNetworkPayFooter
            option={selectedPaymentOption}
            footnoteText={
              viewerMadeThisLink ? "Your payer picks the coin." : payerStrings.sendOnChainOnlyNoSwitching(selectedPaymentOption.chain.name)
            }
            errorMessage={commitErrorMessage}
            isCommitting={isCommitting}
            payButtonIsDisabled={viewerMadeThisLink}
            onPay={() => void payWithOption(selectedPaymentOption)}
            onBack={() => setSelectedOptionKey(null)}
          />
        ) : loadError ? (
          // The slot was gone and the reread failed too: the rows may be out of date, so say so.
          <p id="payment_link_reload_error" role="alert" className="text-center text-sm text-destructive">
            {loadError.message}
          </p>
        ) : null
      }
    >
      <PaymentLinkAmountHero paymentLink={paymentLink} showsSlotsLeft />
      <InvoiceStatusHeading testId="payment_link_status" title={payerStrings.statusChooseHowToPay} className="mb-2.5 px-1 text-[15px] font-medium tracking-normal text-muted-foreground" />
      <CoinChoiceRows
        options={paymentOptions}
        selectedOptionKey={selectedOptionKey}
        onSelectedOptionKeyChange={setSelectedOptionKey}
        rowsAreDisabled={isCommitting}
      />
      {trustOption ? <PaymentTrustLine chainKind={trustOption.chain.kind} /> : null}
    </PageColumn>
  )
}

// The amount in the link's currency, the other currency under it, the note, and while open how many are left.
function PaymentLinkAmountHero({ paymentLink, showsSlotsLeft = false }: { paymentLink: PublicPaymentLink; showsSlotsLeft?: boolean }): ReactNode {
  const { price } = paymentLink
  return (
    <section className="flex flex-col items-center pt-8 pb-6 text-center">
      {price.amount ? (
        <FiatAmountHero amount={price.amount} currency={price.currency} estimatedValue={paymentLink.estimated_value} testId="payment_link_fiat_total" />
      ) : null}
      {paymentLink.note ? (
        <p data-testid="payment_link_note" className="mt-3 line-clamp-2 text-base text-foreground">
          {paymentLink.note}
        </p>
      ) : null}
      {showsSlotsLeft ? (
        <p data-testid="payment_link_slots_left" className="mt-2 rounded-full bg-muted px-3 py-1 text-sm text-muted-foreground tabular-nums">
          {readPayerStrings().slotsLeft(paymentLink.slots_left, paymentLink.quantity)}
        </p>
      ) : null}
    </section>
  )
}
