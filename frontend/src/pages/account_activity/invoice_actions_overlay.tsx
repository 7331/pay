// One of the account's invoices in an overlay: what it is, the link, and what the account may do with it, each refund
// and the cancel after a confirm. Money in a coin the invoice did not ask for goes back by itself where the rules allow,
// so its block has nothing to tap.
import { Ban, Check, CheckCheck, CircleAlert, Copy, ExternalLink, Share, Undo2 } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/confirm_dialog"
import { OneLineLinkText } from "@/components/one_line_link_text"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { useLinkSharing } from "@/hooks/use_link_sharing"
import { formatDecimalForDisplay, shortenHexString } from "@/lib/amount_formatting"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountInvoice } from "@/lib/api_types"
import { sumSeenAmount } from "@/lib/seen_amount"
import { formatLocalDateTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"
import {
  describeInvoiceAmount,
  describeSettleWithPayerLine,
  describeStrayHandlingForAccount,
} from "@/pages/account_activity/invoice_descriptions"
import { InvoiceStatusBadge } from "@/pages/account_activity/invoice_status_badge"
import { listRefundsUnderway } from "@/pages/invoice_payment/invoice_refund_rules"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"

// Nothing paid yet: sharing the link is the job, so Share is the primary.
const unpaidInvoiceStatuses = new Set(["awaiting_asset", "awaiting_payment"])
// A payer can still pay into these, so the link is worth sharing; a closed invoice's link only shows its end.
const shareableInvoiceStatuses = new Set(["awaiting_asset", "awaiting_payment", "underpaid"])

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

function InvoiceActions({ invoice, onInvoiceChange }: { invoice: AccountInvoice; onInvoiceChange(nextInvoice: AccountInvoice): void }) {
  const [busyAction, setBusyAction] = useState("")
  const amountText = describeInvoiceAmount(invoice)
  const { browserCanShare, copyFeedback, copyButtonText, copyLink, shareLink } = useLinkSharing({ linkUrl: invoice.url, amountText })
  const assetSymbol = invoice.asset?.symbol ?? ""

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
  const canCancel = unpaidInvoiceStatuses.has(invoice.status) && !invoice.is_payment_seen && !Number(invoice.amount_received ?? 0)
  // The API refuses to accept an invoice whose own coin is being or was given back (any refund not `failed`).
  const canAcceptPartial = invoice.status === "underpaid" && listRefundsUnderway(invoice).length === 0
  // Only what the API offers (operator-destination invoices, past the window, plain-account senders, over the minimum);
  // any other refund it would refuse.
  const refundableSenders = invoice.refund_offer.is_available ? invoice.refund_offer.senders : []
  const shareIsPrimary = unpaidInvoiceStatuses.has(invoice.status)
  const linkIsShareable = shareableInvoiceStatuses.has(invoice.status)
  const seenAmount = sumSeenAmount(invoice) ?? "0"
  const receivedText = ["paid", "overpaid"].includes(invoice.status)
    ? `${formatDecimalForDisplay(invoice.amount_received ?? seenAmount)} ${assetSymbol}`
    : `${formatDecimalForDisplay(seenAmount)} of ${formatDecimalForDisplay(invoice.amount_due ?? "0")} ${assetSymbol}`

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
  const secondLinkButton = shareIsPrimary ? renderOpenInvoiceButton("secondary") : linkIsShareable && browserCanShare ? renderShareLinkButton("secondary") : null

  return (
    <div className="flex flex-col">
      <dl className="divide-y rounded-2xl border text-sm">
        {invoice.amount_due ? (
          <div className="flex min-h-11 items-center justify-between gap-3 px-4">
            <dt className="text-muted-foreground">Received</dt>
            <dd className="tabular-nums">{receivedText}</dd>
          </div>
        ) : null}
        <div className="flex min-h-11 items-center justify-between gap-3 px-4">
          <dt className="text-muted-foreground">Pays</dt>
          <dd className="font-mono">{shortenHexString(invoice.destination_address, 6)}</dd>
        </div>
        <div className="flex min-h-11 items-center justify-between gap-3 px-4">
          <dt className="text-muted-foreground">Made</dt>
          <dd>{formatLocalDateTime(invoice.created_at)}</dd>
        </div>
      </dl>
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
                <span className="font-mono">{strayPayment.from_address ? shortenHexString(strayPayment.from_address) : "a contract"}</span>
                <span className="text-muted-foreground">
                  {" · "}
                  {strayPayment.is_final ? "not counted" : "confirming"}
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-muted-foreground">This invoice takes {assetSymbol || "another coin"} only, so it wasn't counted.</p>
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
        {refundableSenders.map((refundableSender) => {
          const refundAmountText = `${formatDecimalForDisplay(refundableSender.amount)} ${assetSymbol}`
          const senderText = shortenHexString(refundableSender.from_address)
          return (
            <ConfirmDialog
              key={refundableSender.from_address}
              trigger={
                <Button data-testid="refund_sender_button" variant="secondary" className={cn(touchTargetButtonClassName, "w-full justify-start")} disabled={busyAction !== ""}>
                  {busyAction === `refund_${refundableSender.from_address}` ? <Spinner /> : <Undo2 />}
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
                void runInvoiceAction(`refund_${refundableSender.from_address}`, {
                  path: "/refunds",
                  body: { to_address: refundableSender.from_address, amount: refundableSender.amount },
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
