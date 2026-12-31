// `/activity`'s "Invoices" tab: the account's invoices by day, newest first, older pages on "Load older".
import { Ban, Check, CheckCheck, CircleAlert, Copy, ExternalLink, Share, Undo2 } from "lucide-react"
import { type ReactNode, useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/confirm_dialog"
import { OneLineLinkText } from "@/components/one_line_link_text"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { useLinkSharing } from "@/hooks/use_link_sharing"
import type { PagedList } from "@/hooks/use_paged_list"
import { formatDecimalForDisplay, shortenMiddle, sumSeenAmount } from "@/lib/amount_formatting"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountInvoice, AccountPaymentLink } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { listOfferedSymbols } from "@/lib/payment_options"
import { formatClockTime, formatDayHeading, formatLocalDateTime } from "@/lib/time_formatting"
import { InvoiceStatusBadge, PagedListView, RowSkeletons } from "@/pages/account_activity/account_list_parts"
import { describeInvoiceAmount, describeSettleWithPayerLine, describeStrayHandlingForAccount } from "@/pages/account_activity/invoice_descriptions"
import { invoiceWaitsForItsNetwork, listRefundsUnderway, statusIsPaid, statusIsUnpaid } from "@/pages/invoice_payment/invoice_rules"

// An invoice the payer has not picked a coin for names its accepted coins up to this many, else how many.
const acceptedCoinsNamedAtMost = 3

// The invoices in the server's order (newest first), cut into runs of one local day each.
function groupInvoicesByDay(invoices: AccountInvoice[]): { dayKey: string; dayHeading: string; invoices: AccountInvoice[] }[] {
  const dayGroups: { dayKey: string; dayHeading: string; invoices: AccountInvoice[] }[] = []
  for (const invoice of invoices) {
    const dayKey = new Date(invoice.created_at).toDateString()
    const lastDayGroup = dayGroups.at(-1)
    if (lastDayGroup?.dayKey === dayKey) lastDayGroup.invoices.push(invoice)
    else dayGroups.push({ dayKey, dayHeading: formatDayHeading(invoice.created_at), invoices: [invoice] })
  }
  return dayGroups
}

// The coin, or the coins on offer while the payer hasn't picked; empty on an invoice that ended before a pick.
function describeInvoiceCoins(invoice: AccountInvoice): string {
  const offeredSymbols = listOfferedSymbols(invoice)
  return offeredSymbols.length <= acceptedCoinsNamedAtMost ? offeredSymbols.join(", ") : `${offeredSymbols.length} coins`
}

// Under the note: the coins and the time; for an invoice a payer made from a quantity link, that link's sales instead
// of the coins; for an open one whose network is switched off, that.
function describeInvoiceRowLine(invoice: AccountInvoice, paymentLinkById: Map<string, AccountPaymentLink>): string {
  if (invoiceWaitsForItsNetwork(invoice)) return `Network switched off · ${formatClockTime(invoice.created_at)}`
  const paymentLink = invoice.payment_link_id === null ? undefined : paymentLinkById.get(invoice.payment_link_id)
  const leadText = paymentLink ? `Link · ${paymentLink.paid_count} of ${paymentLink.quantity} sold` : describeInvoiceCoins(invoice)
  return [leadText, formatClockTime(invoice.created_at)].filter(Boolean).join(" · ")
}

export function AccountInvoiceList({
  invoiceList,
  paymentLinks,
  onOpenInvoice,
}: {
  invoiceList: PagedList<AccountInvoice>
  // Null while they load: a row then has no link name yet.
  paymentLinks: AccountPaymentLink[] | null
  onOpenInvoice(invoiceId: string): void
}) {
  const paymentLinkById = new Map(paymentLinks?.map((paymentLink) => [paymentLink.id, paymentLink]))
  return (
    <PagedListView
      list={invoiceList}
      name="invoices"
      skeleton={<RowSkeletons rowCount={3} className="mt-2" />}
      emptyContent={
        <Empty>
          <EmptyHeader>
            <EmptyTitle>No invoices yet</EmptyTitle>
          </EmptyHeader>
        </Empty>
      }
      loadOlderButtonId="load_older_invoices_button"
    >
      {(invoices) => (
        <div id="invoice_list">
          {groupInvoicesByDay(invoices).map((dayGroup) => (
            <section key={dayGroup.dayKey}>
              <h2 className="mt-3 mb-1.5 px-1 text-sm font-medium text-muted-foreground">{dayGroup.dayHeading}</h2>
              <ItemGroup className="gap-0 rounded-2xl border">
                {dayGroup.invoices.map((invoice) => (
                  <Item key={invoice.id} asChild size="sm" className="min-h-16 rounded-none border-b-border first:rounded-t-2xl last:rounded-b-2xl last:border-b-transparent">
                    <button type="button" data-testid="invoice_row" onClick={() => onOpenInvoice(invoice.id)} className="w-full text-left">
                      <ItemContent className="min-w-0">
                        <ItemTitle className={cn("block w-full truncate", !invoice.note && "font-normal text-muted-foreground")}>{invoice.note || "No note"}</ItemTitle>
                        <ItemDescription className="truncate">{describeInvoiceRowLine(invoice, paymentLinkById)}</ItemDescription>
                      </ItemContent>
                      <ItemActions className="flex-col items-end gap-1">
                        <span className="font-medium tabular-nums">{describeInvoiceAmount(invoice)}</span>
                        <InvoiceStatusBadge invoiceStatus={invoice.status} paymentIsSeen={invoice.is_payment_seen} />
                      </ItemActions>
                    </button>
                  </Item>
                ))}
              </ItemGroup>
            </section>
          ))}
        </div>
      )}
    </PagedListView>
  )
}

// One of the account's invoices in an overlay: what it is, the link, and what the account may do with it, each refund
// and the cancel after a confirm. Money in a coin the invoice did not ask for goes back by itself where the rules allow,
// so its block has nothing to tap.
export function InvoiceActionsOverlay({
  invoice,
  onClose,
  onInvoiceChange,
}: {
  invoice: AccountInvoice | null
  onClose(): void
  onInvoiceChange(nextInvoice: AccountInvoice): void
}) {
  return (
    <ResponsiveSheet
      isOpen={invoice !== null}
      onOpenChange={(isOpen) => !isOpen && onClose()}
      title={invoice ? describeInvoiceAmount(invoice) : ""}
      titleClassName="text-3xl tabular-nums"
      titleAside={invoice ? <InvoiceStatusBadge invoiceStatus={invoice.status} paymentIsSeen={invoice.is_payment_seen} /> : null}
      description={invoice?.note || "No note"}
      dialogClassName="p-6"
      testId="invoice_actions_overlay"
    >
      {invoice ? <InvoiceActions key={invoice.id} invoice={invoice} onInvoiceChange={onInvoiceChange} /> : null}
    </ResponsiveSheet>
  )
}

// What arrived, beside what was asked until the invoice is paid; null before a coin is picked.
function describeReceivedAmount(invoice: AccountInvoice): string | null {
  const { asset, amount_due: amountDue, amount_received: amountReceived } = invoice
  if (!asset || amountDue === null || amountReceived === null) return null
  if (statusIsPaid(invoice.status)) return `${formatDecimalForDisplay(amountReceived)} ${asset.symbol}`
  return `${formatDecimalForDisplay(sumSeenAmount(invoice) ?? amountReceived)} of ${formatDecimalForDisplay(amountDue)} ${asset.symbol}`
}

function InvoiceActions({ invoice, onInvoiceChange }: { invoice: AccountInvoice; onInvoiceChange(nextInvoice: AccountInvoice): void }) {
  const [busyAction, setBusyAction] = useState("")
  const amountText = describeInvoiceAmount(invoice)
  const { browserCanShare, copyFeedback, copyButtonText, copyLink, shareLink } = useLinkSharing({ linkUrl: invoice.url, amountText })

  async function runInvoiceAction(actionName: string, { path, body, successText }: { path: string; body?: unknown; successText: string }) {
    setBusyAction(actionName)
    try {
      const nextInvoice = await fetchApiJson<AccountInvoice>(`/api/v1/invoices/${encodeURIComponent(invoice.id)}${path}`, { method: "POST", body })
      onInvoiceChange(nextInvoice)
      toast.success(successText)
    } catch (actionError) {
      toast.error(describeError(actionError))
    } finally {
      setBusyAction("")
    }
  }

  const settleWithPayerLine = describeSettleWithPayerLine(invoice)
  const receivedText = describeReceivedAmount(invoice)
  // Nobody can pay it and the server settles nothing there until the network is back.
  const isWaitingForNetwork = invoiceWaitsForItsNetwork(invoice)
  // Nothing paid yet: sharing the link is the job, so Share is the primary.
  const shareIsPrimary = statusIsUnpaid(invoice.status) && !isWaitingForNetwork
  const canCancel = shareIsPrimary && !invoice.is_payment_seen && sumSeenAmount(invoice) === null
  // The API accepts no invoice whose own coin is being or was given back (any refund not `failed`).
  const canAcceptPartial = invoice.status === "underpaid" && !isWaitingForNetwork && listRefundsUnderway(invoice).length === 0
  // Only what the API offers (operator-destination invoices, past the window, plain-account senders, over the minimum);
  // it sends no other refund.
  const { asset, refund_offer: refundOffer } = invoice
  const refundableSenders = asset && refundOffer.is_available ? refundOffer.senders.map((sender) => ({ ...sender, amountText: `${formatDecimalForDisplay(sender.amount)} ${asset.symbol}` })) : []

  const copyLinkButton = (
    <Button id="copy_invoice_link_button" variant="secondary" className={cn(touchTargetButtonClassName, "w-full")} onClick={() => void copyLink()}>
      {copyFeedback === "copied" ? <Check /> : <Copy />} {copyButtonText}
    </Button>
  )
  const renderShareLinkButton = (variant: "default" | "secondary") => (
    <Button
      id="share_invoice_link_button"
      variant={variant}
      className={cn(variant === "default" ? primaryActionButtonClassName : touchTargetButtonClassName, "w-full")}
      onClick={() => void shareLink()}
    >
      {browserCanShare ? <Share /> : <Copy />} {browserCanShare ? "Share link" : copyButtonText}
    </Button>
  )
  const renderOpenInvoiceButton = (variant: "default" | "secondary") => (
    <Button id="open_invoice_button" asChild variant={variant} className={cn(variant === "default" ? primaryActionButtonClassName : touchTargetButtonClassName, "w-full")}>
      <a href={`/i/${encodeURIComponent(invoice.id)}`}>
        Open invoice <ExternalLink />
      </a>
    </Button>
  )

  // Without the Web Share API "Share link" is only a copy, so it never sits beside "Copy link".
  const firstLinkButton = shareIsPrimary && !browserCanShare ? null : copyLinkButton
  let secondLinkButton: ReactNode = null
  if (shareIsPrimary) secondLinkButton = renderOpenInvoiceButton("secondary")
  // A payer can still top up an underpaid invoice; a closed one's link only shows its end.
  else if (invoice.status === "underpaid" && !isWaitingForNetwork && browserCanShare) secondLinkButton = renderShareLinkButton("secondary")

  return (
    <div className="flex flex-col">
      <dl className="divide-y rounded-2xl border text-sm">
        {receivedText ? (
          <div className="flex min-h-11 items-center justify-between gap-3 px-4">
            <dt className="text-muted-foreground">Received</dt>
            <dd className="tabular-nums">{receivedText}</dd>
          </div>
        ) : null}
        <div className="flex min-h-11 items-center justify-between gap-3 px-4">
          <dt className="text-muted-foreground">Pays</dt>
          <dd className="font-mono">{shortenMiddle(invoice.destination_address, { keptAtStart: 8, keptAtEnd: 6 })}</dd>
        </div>
        <div className="flex min-h-11 items-center justify-between gap-3 px-4">
          <dt className="text-muted-foreground">Made</dt>
          <dd>{formatLocalDateTime(invoice.created_at)}</dd>
        </div>
      </dl>
      {isWaitingForNetwork ? (
        <p data-testid="invoice_network_off_line" className="mt-3 flex items-start gap-2 rounded-2xl border border-warning/40 bg-warning/10 p-4 text-sm">
          <CircleAlert className="mt-0.5 size-4 shrink-0 text-warning" /> This network is switched off on this server. Nobody can pay this invoice, and you can't
          settle it, until it's back on.
        </p>
      ) : null}
      {settleWithPayerLine ? (
        <p data-testid="settle_with_payer_line" className="mt-3 flex items-start gap-2 rounded-2xl border border-warning/40 bg-warning/10 p-4 text-sm">
          <CircleAlert className="mt-0.5 size-4 shrink-0 text-warning" /> {settleWithPayerLine}
        </p>
      ) : null}
      {invoice.stray_payments.length > 0 ? (
        <div data-testid="invoice_stray_payment_block" className="mt-3 rounded-2xl border border-warning/40 bg-warning/10 p-4 text-sm">
          <p className="flex items-center gap-2 font-medium">
            <CircleAlert className="size-4 shrink-0 text-warning" /> Wrong coin received
          </p>
          <ul className="mt-1.5 flex flex-col gap-1">
            {invoice.stray_payments.map((strayPayment, strayPaymentIndex) => (
              <li key={`${strayPayment.transaction_hash ?? "no_transaction"}_${strayPaymentIndex}`} data-testid="invoice_stray_payment_row" className="tabular-nums">
                {formatDecimalForDisplay(strayPayment.amount)} {strayPayment.asset_symbol} from{" "}
                <span className="font-mono">{strayPayment.from_address ? shortenMiddle(strayPayment.from_address) : "a contract"}</span>
                <span className="text-muted-foreground">
                  {" · "}
                  {strayPayment.is_final ? "not counted" : "confirming"}
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-muted-foreground">This invoice takes {invoice.asset?.symbol ?? "another coin"} only, so it wasn't counted.</p>
          <p data-testid="stray_refund_handling_line" className="mt-1.5">
            {describeStrayHandlingForAccount(invoice)}
          </p>
        </div>
      ) : null}
      <OneLineLinkText linkUrl={invoice.url} testId="invoice_drawer_link" className="mt-3 px-1 text-xs select-all" />
      {/* Unpaid: Share is the primary below, copy and open beside each other. Otherwise copy (and share while a
          payer can still top up) here, and "Open invoice" is the primary. */}
      <div className={cn("mt-2 grid gap-2", firstLinkButton && secondLinkButton && "grid-cols-2")}>
        {firstLinkButton}
        {secondLinkButton}
      </div>
      {canCancel || canAcceptPartial || refundableSenders.length > 0 ? <Separator className="my-4" /> : null}
      <div className="flex flex-col gap-2">
        {refundableSenders.map(({ from_address: fromAddress, amount, amountText: refundAmountText }) => {
          const senderText = shortenMiddle(fromAddress)
          return (
            <ConfirmDialog
              key={fromAddress}
              trigger={
                <Button data-testid="refund_sender_button" variant="secondary" className={cn(touchTargetButtonClassName, "w-full justify-start")} disabled={busyAction !== ""}>
                  {busyAction === `refund_${fromAddress}` ? <Spinner /> : <Undo2 />}
                  Refund {refundAmountText} to {senderText}
                </Button>
              }
              title={`Refund ${refundAmountText} to ${senderText}?`}
              description={
                invoice.status === "underpaid"
                  ? "It goes back to the wallet that sent it, and this invoice closes. This can't be undone."
                  : "The extra goes back to the wallet that sent it. This can't be undone."
              }
              confirmContent={`Refund ${refundAmountText}`}
              confirmVariant="default"
              confirmButtonTestId="confirm_refund_sender_button"
              onConfirm={() =>
                void runInvoiceAction(`refund_${fromAddress}`, {
                  path: "/refunds",
                  body: { to_address: fromAddress, amount },
                  successText: "Refund queued.",
                })
              }
            />
          )
        })}
        {canAcceptPartial ? (
          <Button variant="secondary" className={cn(touchTargetButtonClassName, "w-full justify-start")} disabled={busyAction !== ""} onClick={() => void runInvoiceAction("accept_partial_payment", { path: "/accept-partial-payment", successText: "Accepted as paid." })}>
            {busyAction === "accept_partial_payment" ? <Spinner /> : <CheckCheck />} Accept what arrived as paid
          </Button>
        ) : null}
        {canCancel ? (
          <ConfirmDialog
            trigger={
              <Button id="cancel_invoice_button" variant="destructive" className={cn(touchTargetButtonClassName, "w-full justify-start")} disabled={busyAction !== ""}>
                {busyAction === "cancel" ? <Spinner /> : <Ban />} Cancel invoice
              </Button>
            }
            title={`Cancel this ${amountText} invoice?`}
            description="The link stops working for the payer. This can't be undone."
            confirmContent="Cancel invoice"
            confirmButtonId="confirm_cancel_invoice_button"
            onConfirm={() => void runInvoiceAction("cancel", { path: "/cancel", successText: "Invoice cancelled." })}
          />
        ) : null}
      </div>
      <div className="mt-4 flex flex-col">{shareIsPrimary ? renderShareLinkButton("default") : renderOpenInvoiceButton("default")}</div>
    </div>
  )
}
