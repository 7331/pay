// The invoices a quantity link's payers or a schedule made, in that one's drawer: a page at a time, each row opening
// its payer page in a new tab.
import { ChevronRight } from "lucide-react"

import { LoadProblem } from "@/components/load_problem"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { usePagedList } from "@/hooks/use_paged_list"
import type { AccountInvoice } from "@/lib/api_types"
import { InvoiceStatusBadge } from "@/pages/account_activity/invoice_status_badge"
import { LoadOlderButton } from "@/pages/account_activity/load_older_button"

// Keyed by the link or schedule: another one's drawer starts from an empty list.
export function DrawerInvoiceList({
  listId,
  invoicesPath,
  reloadCount,
  emptyText,
  listName,
  describeRow,
}: {
  listId: string
  invoicesPath: string
  // Changes when an account event arrives, so an open drawer's invoices follow.
  reloadCount: number
  emptyText: string
  // What the error line calls these invoices.
  listName: string
  describeRow(invoice: AccountInvoice): { title: string; line: string }
}) {
  const invoiceList = usePagedList<AccountInvoice>(invoicesPath, reloadCount)
  const loadProblem = <LoadProblem name={listName} loadError={invoiceList.loadError} neverLoaded={invoiceList.rows === null} onRetry={invoiceList.reloadShownRows} />
  if (invoiceList.rows === null) return invoiceList.loadError ? loadProblem : <Skeleton className="h-14 w-full rounded-2xl" />
  if (invoiceList.rows.length === 0) {
    return (
      <>
        {loadProblem}
        <p className="px-1 py-3 text-sm text-muted-foreground">{emptyText}</p>
      </>
    )
  }
  return (
    <>
      {loadProblem}
      <ItemGroup id={listId} className="gap-0 rounded-2xl border">
        {invoiceList.rows.map((invoice) => {
          const { title, line } = describeRow(invoice)
          return (
            <Item key={invoice.id} asChild size="sm" className="min-h-14 rounded-none border-b-border last:border-b-transparent">
              <a href={`/i/${encodeURIComponent(invoice.id)}`} target="_blank" rel="noopener noreferrer">
                <ItemContent className="min-w-0">
                  <ItemTitle className="tabular-nums">{title}</ItemTitle>
                  <ItemDescription className="truncate">{line}</ItemDescription>
                </ItemContent>
                <ItemActions>
                  <InvoiceStatusBadge invoiceStatus={invoice.status} paymentIsSeen={invoice.is_payment_seen} />
                  <ChevronRight className="size-4 text-muted-foreground" />
                </ItemActions>
              </a>
            </Item>
          )
        })}
      </ItemGroup>
      <LoadOlderButton id={`load_older_${listId}_button`} list={invoiceList} />
    </>
  )
}
