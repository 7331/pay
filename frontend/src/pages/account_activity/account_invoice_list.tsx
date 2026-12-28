// `/activity`'s "Invoices" tab: the account's invoices by day, newest first, older pages on "Load older".
import { LoadProblem } from "@/components/load_problem"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import type { PagedList } from "@/hooks/use_paged_list"
import type { AccountInvoice, AccountPaymentLink } from "@/lib/api_types"
import { cn } from "@/lib/class_names"
import { listOfferedSymbols } from "@/lib/payment_options"
import { formatClockTime, formatDayHeading } from "@/lib/time_formatting"
import { describeInvoiceAmount } from "@/pages/account_activity/invoice_descriptions"
import { InvoiceStatusBadge } from "@/pages/account_activity/invoice_status_badge"
import { LoadOlderButton } from "@/pages/account_activity/load_older_button"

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
// of the coins.
function describeInvoiceRowLine(invoice: AccountInvoice, paymentLinkById: Map<string, AccountPaymentLink>): string {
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
  paymentLinks: AccountPaymentLink[]
  onOpenInvoice(invoiceId: string): void
}) {
  const loadProblem = <LoadProblem name="invoices" loadError={invoiceList.loadError} neverLoaded={invoiceList.rows === null} onRetry={invoiceList.reloadShownRows} />
  if (invoiceList.rows === null) {
    if (invoiceList.loadError) return loadProblem
    return (
      <div className="mt-2 flex flex-col gap-2">
        {[0, 1, 2].map((placeholderIndex) => (
          <Skeleton key={placeholderIndex} className="h-16 w-full rounded-2xl" />
        ))}
      </div>
    )
  }
  if (invoiceList.rows.length === 0) {
    return (
      <>
        {loadProblem}
        <Empty>
          <EmptyHeader>
            <EmptyTitle>No invoices yet</EmptyTitle>
          </EmptyHeader>
        </Empty>
      </>
    )
  }
  const paymentLinkById = new Map(paymentLinks.map((paymentLink) => [paymentLink.id, paymentLink]))
  return (
    <>
      {loadProblem}
      <div id="invoice_list">
        {groupInvoicesByDay(invoiceList.rows).map((dayGroup) => (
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
      <LoadOlderButton id="load_older_invoices_button" list={invoiceList} />
    </>
  )
}
