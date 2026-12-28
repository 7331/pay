// `/i/:invoice_id`, the payer's page: one screen per state, at most a forward and a back button, no username anywhere.
// Polls while the invoice can change. The tab that just made the invoice lands here with the share overlay on top (its
// history entry says so); everyone else gets the payer page alone.
import { Fragment, useState } from "react"
import { Link, useParams } from "react-router"

import { InterfaceLabelsContext } from "@/components/interface_labels_context"
import { PageColumn } from "@/components/page_column"
import { PageContentRisesInContext } from "@/components/page_content_rises_in_context"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { useCurrentTimeEverySecond } from "@/hooks/use_current_time_every_second"
import { useInvoicePolling } from "@/hooks/use_invoice_polling"
import { usePayerDocumentLanguage } from "@/hooks/use_payer_document_language"
import type { PublicInvoice } from "@/lib/api_types"
import {
  buildCoinNetworkConfirmationKey,
  readCoinNetworkConfirmation,
  rememberCoinNetworkConfirmation,
} from "@/lib/coin_network_confirmation"
import { InvoiceCoinChoiceScreen } from "@/pages/invoice_payment/coin_choice_screen"
import { CreatorShareLayer } from "@/pages/invoice_payment/creator_share_layer"
import { useInvoicePageActions } from "@/pages/invoice_payment/invoice_page_actions"
import { InvoiceStatusHeading, InvoiceTopBar } from "@/pages/invoice_payment/invoice_screen_parts"
import { classifyInvoiceView } from "@/pages/invoice_payment/invoice_view_rules"
import { PaymentCheckSheet } from "@/pages/invoice_payment/payment_check_sheet"
import { InvoiceSendPaymentScreen } from "@/pages/invoice_payment/send_payment_screen"
import {
  InvoiceClosedScreen,
  InvoiceConfirmingScreen,
  InvoicePaidScreen,
  InvoicePriceLapsedScreen,
  InvoiceRefundUnderwayScreen,
} from "@/pages/invoice_payment/settled_screens"
import { primaryActionButtonClassName } from "@/lib/button_size_class_names"
import { readPayerStrings } from "@/lib/payer_language"
import { cn } from "@/lib/class_names"

// main.tsx loads this route through Promise.all beside the payer language, which knip does not follow.
/** @public */
export function InvoicePaymentPage() {
  usePayerDocumentLanguage()
  const { invoiceId = "" } = useParams()
  return (
    <CreatorShareLayer accountApiPath={`/api/v1/invoices/${encodeURIComponent(invoiceId)}`}>
      <InterfaceLabelsContext value={readPayerStrings().interfaceLabels}>
        {/* The key: another invoice starts afresh, with none of this one's wallet or check state. */}
        <InvoicePaymentScreens key={invoiceId} invoiceId={invoiceId} />
      </InterfaceLabelsContext>
    </CreatorShareLayer>
  )
}

// Whether the payer confirmed this invoice's coin and network: this page's tap, or one remembered in sessionStorage.
function useCoinNetworkConfirmation(invoice: PublicInvoice | null): {
  coinNetworkIsConfirmed: boolean
  confirmCoinNetwork(confirmedInvoice: PublicInvoice): void
} {
  const [confirmationKeysThisPage, setConfirmationKeysThisPage] = useState<string[]>([])
  const confirmationKey = invoice?.asset && invoice.chain ? buildCoinNetworkConfirmationKey(invoice.id, invoice.chain.id, invoice.asset.symbol) : null
  const coinNetworkIsConfirmed =
    confirmationKey !== null && (confirmationKeysThisPage.includes(confirmationKey) || readCoinNetworkConfirmation(confirmationKey))
  function confirmCoinNetwork(confirmedInvoice: PublicInvoice) {
    if (!confirmedInvoice.asset || !confirmedInvoice.chain) return
    const confirmedKey = buildCoinNetworkConfirmationKey(confirmedInvoice.id, confirmedInvoice.chain.id, confirmedInvoice.asset.symbol)
    rememberCoinNetworkConfirmation(confirmedKey)
    setConfirmationKeysThisPage((keys) => [...keys, confirmedKey])
  }
  return { coinNetworkIsConfirmed, confirmCoinNetwork }
}

function InvoicePaymentScreens({ invoiceId }: { invoiceId: string }) {
  const { invoice, loadError, connectionProblemMessage, applyInvoiceAndResumePolling } = useInvoicePolling(invoiceId)
  const currentTimeMilliseconds = useCurrentTimeEverySecond()
  const pageActions = useInvoicePageActions(invoice, applyInvoiceAndResumePolling)
  const { coinNetworkIsConfirmed, confirmCoinNetwork } = useCoinNetworkConfirmation(invoice)
  const payerStrings = readPayerStrings()
  // On the page, not the send screen: a payment the check finds moves the page to another screen under the open sheet.
  const [paymentCheckSheetIsOpen, setPaymentCheckSheetIsOpen] = useState(false)
  const [paymentCheckOpeningCount, setPaymentCheckOpeningCount] = useState(0)
  function openPaymentCheck() {
    setPaymentCheckOpeningCount((openingCount) => openingCount + 1)
    setPaymentCheckSheetIsOpen(true)
  }

  if (!invoice) {
    return (
      <PageColumn
        topBar={<InvoiceTopBar />}
        footer={
          loadError ? (
            <Button asChild variant="secondary" className={cn(primaryActionButtonClassName, "w-full")}>
              <Link to="/">{payerStrings.makeYourOwnInvoice}</Link>
            </Button>
          ) : undefined
        }
      >
        {loadError ? (
          <section className="flex flex-1 flex-col items-center justify-center gap-2 pb-16 text-center">
            <InvoiceStatusHeading title={loadError.linkIsDead ? payerStrings.thisLinkDoesNotWork : payerStrings.pageCouldNotLoad} />
            <p className="text-[15px] text-muted-foreground">{loadError.message}</p>
          </section>
        ) : (
          <section aria-busy="true" className="flex flex-col items-center gap-4 pt-10">
            <Skeleton className="h-14 w-48 rounded-2xl" />
            <Skeleton className="h-5 w-32" />
            <Skeleton className="mt-6 size-[220px] rounded-3xl" />
            <Skeleton className="h-10 w-full rounded-xl" />
          </section>
        )}
      </PageColumn>
    )
  }

  const invoiceViewKind = classifyInvoiceView(invoice)
  // A coin fixed without this tab's tap (one coin only, or committed elsewhere) is confirmed on the coin screen first.
  const viewKind = invoiceViewKind === "send_payment" && !coinNetworkIsConfirmed ? "choose_coin" : invoiceViewKind
  // currentTimeMilliseconds re-renders the page each second, so a deadline passing switches the screen by itself.
  const screen = (() => {
    switch (viewKind) {
      case "send_payment":
        return (
          <InvoiceSendPaymentScreen
            invoice={invoice}
            currentTimeMilliseconds={currentTimeMilliseconds}
            pageActions={pageActions}
            onOpenPaymentCheck={openPaymentCheck}
          />
        )
      case "choose_coin":
        return (
          <InvoiceCoinChoiceScreen
            invoice={invoice}
            onInvoiceChange={applyInvoiceAndResumePolling}
            onCoinNetworkConfirmed={confirmCoinNetwork}
          />
        )
      case "price_lapsed":
        return <InvoicePriceLapsedScreen invoice={invoice} pageActions={pageActions} onInvoiceChange={applyInvoiceAndResumePolling} />
      case "refund_underway":
        return <InvoiceRefundUnderwayScreen invoice={invoice} />
      case "confirming":
        return <InvoiceConfirmingScreen invoice={invoice} />
      case "paid":
        return <InvoicePaidScreen invoice={invoice} pageActions={pageActions} />
      default:
        return <InvoiceClosedScreen invoice={invoice} pageActions={pageActions} />
    }
  })()

  return (
    <>
      {connectionProblemMessage ? (
        <Alert variant="destructive" className="fixed inset-x-3 top-3 z-50 mx-auto w-auto max-w-[416px] shadow-lg">
          <AlertDescription>{payerStrings.connectionProblemStillTrying(connectionProblemMessage)}</AlertDescription>
        </Alert>
      ) : null}
      {/* A state change remounts the screen: its content rises in, the top bar stays still and no frame goes blank. */}
      <PageContentRisesInContext value={true}>
        <Fragment key={`${viewKind}:${invoice.status}:${coinNetworkIsConfirmed}`}>{screen}</Fragment>
      </PageContentRisesInContext>
      {invoice.asset ? (
        <PaymentCheckSheet
          key={paymentCheckOpeningCount}
          invoice={invoice}
          isOpen={paymentCheckSheetIsOpen}
          onOpenChange={setPaymentCheckSheetIsOpen}
          onInvoiceChange={applyInvoiceAndResumePolling}
        />
      ) : null}
    </>
  )
}
