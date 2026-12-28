// `/activity`'s "Links" tab: the account's quantity links (loaded by the page), each row "Sold 3 of 10", and a drawer per
// link with its payers and "Close link".
import { Ban, Check, ChevronRight, Copy, ExternalLink, Share } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/confirm_dialog"
import { Button } from "@/components/ui/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerFooter, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { useLinkSharing } from "@/hooks/use_link_sharing"
import type { PagedList } from "@/hooks/use_paged_list"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountPaymentLink, PaymentLinkStatus } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { formatPrice } from "@/lib/invoice_price"
import { formatShortTime } from "@/lib/time_formatting"
import { DrawerInvoiceList, OpenableRowCard, PagedListView, RowBadge } from "@/pages/account_activity/account_list_parts"
import { describeInvoiceLine } from "@/pages/account_activity/invoice_descriptions"

export function AccountPaymentLinkList({ paymentLinkList, liveReloadCount }: { paymentLinkList: PagedList<AccountPaymentLink>; liveReloadCount: number }) {
  const [openedPaymentLinkId, setOpenedPaymentLinkId] = useState<string | null>(null)
  const openedPaymentLink = paymentLinkList.rows?.find((paymentLink) => paymentLink.id === openedPaymentLinkId) ?? null

  return (
    <>
      <PagedListView
        list={paymentLinkList}
        name="links"
        loadOlderButtonId="load_older_payment_links_button"
        emptyContent={
          <Empty>
            <EmptyHeader>
              <EmptyTitle>No links for several payers yet</EmptyTitle>
              <EmptyDescription>In New, Options, set "How many payers" above 1.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
      >
        {(shownRows) => (
          <ItemGroup id="payment_link_list" className="gap-2">
            {shownRows.map((paymentLink) => (
              <OpenableRowCard key={paymentLink.id} testId="payment_link_row" onOpen={() => setOpenedPaymentLinkId(paymentLink.id)}>
                <ItemContent className="min-w-0">
                  <ItemTitle className="tabular-nums">
                    {formatPrice(paymentLink.price)} <span className="font-normal text-muted-foreground">× {paymentLink.quantity}</span>
                  </ItemTitle>
                  <ItemDescription data-testid="payment_link_row_sales" className="truncate">
                    {[describePaymentLinkSales(paymentLink), paymentLink.note].filter(Boolean).join(" · ")}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  <PaymentLinkStatusBadge paymentLinkStatus={paymentLink.status} />
                  <ChevronRight className="size-4 text-muted-foreground" />
                </ItemActions>
              </OpenableRowCard>
            ))}
          </ItemGroup>
        )}
      </PagedListView>
      <PaymentLinkDrawer
        paymentLink={openedPaymentLink}
        reloadCount={liveReloadCount}
        onClose={() => setOpenedPaymentLinkId(null)}
        onPaymentLinkChange={(nextPaymentLink) => paymentLinkList.changeRow(nextPaymentLink.id, () => nextPaymentLink)}
      />
    </>
  )
}

function PaymentLinkSharingButtons({ paymentLink }: { paymentLink: AccountPaymentLink }) {
  const { copyFeedback, copyButtonText, copyLink, shareLink } = useLinkSharing({ linkUrl: paymentLink.url, amountText: formatPrice(paymentLink.price) })
  return (
    <div className="mt-2 grid grid-cols-2 gap-2">
      <Button id="copy_payment_link_button" variant="secondary" className={touchTargetButtonClassName} onClick={() => void copyLink()}>
        {copyFeedback === "copied" ? <Check /> : <Copy />} {copyButtonText}
      </Button>
      <Button variant="secondary" className={touchTargetButtonClassName} onClick={() => void shareLink()}>
        <Share /> Share
      </Button>
    </div>
  )
}

// One of the account's quantity links in a drawer: sold N of M, the link (copy, share, open), the payers' invoices under
// it, and "Close link" after a confirm: no new payer after that, invoices already made run their course.
function PaymentLinkDrawer({
  paymentLink,
  reloadCount,
  onClose,
  onPaymentLinkChange,
}: {
  paymentLink: AccountPaymentLink | null
  // Changes when an account event arrives, so the open drawer's invoices follow.
  reloadCount: number
  onClose(): void
  onPaymentLinkChange(nextPaymentLink: AccountPaymentLink): void
}) {
  const [isClosing, setIsClosing] = useState(false)

  async function closePaymentLink(paymentLinkToClose: AccountPaymentLink) {
    setIsClosing(true)
    try {
      const closedPaymentLink = await fetchApiJson<AccountPaymentLink>(
        `/api/v1/payment-links/${encodeURIComponent(paymentLinkToClose.id)}/close`,
        { method: "POST" },
      )
      onPaymentLinkChange(closedPaymentLink)
      toast.success("Link closed.")
    } catch (closeError) {
      toast.error(describeError(closeError))
    } finally {
      setIsClosing(false)
    }
  }

  return (
    <Drawer open={paymentLink !== null} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DrawerContent className="sm:mx-auto sm:max-w-[440px]">
        {paymentLink ? (
          <div className="mx-auto w-full max-w-[440px] overflow-y-auto px-5">
            <DrawerHeader className="items-start px-0 pt-5 text-left md:text-left">
              <div className="flex w-full items-center justify-between gap-3">
                <DrawerTitle className="text-3xl font-semibold tracking-tight tabular-nums">{formatPrice(paymentLink.price)}</DrawerTitle>
                <PaymentLinkStatusBadge paymentLinkStatus={paymentLink.status} />
              </div>
              <DrawerDescription className="text-[15px]">{paymentLink.note || "No note"}</DrawerDescription>
            </DrawerHeader>
            <p id="payment_link_drawer_sales" className="text-[15px] font-medium tabular-nums">
              {describePaymentLinkSales(paymentLink)}
            </p>
            <p data-testid="payment_link_drawer_link" className="mt-3 px-1 font-mono text-xs break-all text-muted-foreground select-all">
              {paymentLink.url}
            </p>
            <PaymentLinkSharingButtons paymentLink={paymentLink} />
            <Separator className="my-4" />
            <h2 className="mb-2 px-1 text-sm font-medium text-muted-foreground">Payers</h2>
            <DrawerInvoiceList
              key={paymentLink.id}
              listId="payment_link_invoice_list"
              invoicesPath={`/api/v1/payment-links/${encodeURIComponent(paymentLink.id)}/invoices`}
              reloadCount={reloadCount}
              emptyText="Nobody yet. Share the link."
              listName="the payers"
              describeRow={(payerInvoice) => ({
                title: payerInvoice.asset?.symbol ?? "No coin yet",
                line: [formatShortTime(payerInvoice.created_at), describeInvoiceLine({ ...payerInvoice, note: "" })].filter(Boolean).join(" · "),
              })}
            />
            {paymentLink.status !== "closed" ? (
              <ConfirmDialog
                trigger={
                  <Button id="close_payment_link_button" variant="destructive" className={cn(touchTargetButtonClassName, "mt-4 w-full justify-start")} disabled={isClosing}>
                    {isClosing ? <Spinner /> : <Ban />} Close link
                  </Button>
                }
                title={`Close this ${formatPrice(paymentLink.price)} link?`}
                description="Nobody new can pay it. Invoices already started can still be paid. This can't be undone."
                cancelText="Keep it open"
                confirmContent="Close link"
                confirmButtonId="confirm_close_payment_link_button"
                onConfirm={() => void closePaymentLink(paymentLink)}
              />
            ) : null}
            <DrawerFooter className="px-0">
              <Button asChild className={cn(primaryActionButtonClassName, "w-full")}>
                <a href={`/l/${encodeURIComponent(paymentLink.id)}`}>
                  Open link <ExternalLink />
                </a>
              </Button>
            </DrawerFooter>
          </div>
        ) : null}
      </DrawerContent>
    </Drawer>
  )
}

// "Sold 3 of 10", plus how many hold a slot while they pay ("· 1 paying now").
function describePaymentLinkSales(paymentLink: AccountPaymentLink): string {
  const payingCount = paymentLink.slots_held - paymentLink.paid_count
  return `Sold ${paymentLink.paid_count} of ${paymentLink.quantity}${payingCount > 0 ? ` · ${payingCount} paying now` : ""}`
}

const statusLabels: Record<PaymentLinkStatus, string> = {
  open: "Selling",
  all_taken: "All taken",
  sold_out: "Sold out",
  closed: "Closed",
}

const statusClassNames: Partial<Record<PaymentLinkStatus, string>> = {
  sold_out: "bg-success/15 text-success",
  all_taken: "bg-foreground/10 text-foreground",
}

function PaymentLinkStatusBadge({ paymentLinkStatus }: { paymentLinkStatus: PaymentLinkStatus }) {
  return <RowBadge className={statusClassNames[paymentLinkStatus]}>{statusLabels[paymentLinkStatus] ?? paymentLinkStatus}</RowBadge>
}
