// What the lists of `/activity` share. One list: a skeleton until its first page answers, "Try again" when a read failed, the empty text,
// or its rows with "Load older" while there are more pages.
import { ChevronDown, ChevronRight } from "lucide-react"
import type { ReactNode } from "react"

import { LoadState } from "@/components/load_state"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { type PagedList, usePagedList } from "@/hooks/use_paged_list"
import type { AccountInvoice, InvoiceStatus } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { statusIsUnpaid } from "@/pages/invoice_payment/invoice_rules"

export function PagedListView<Row>({
  list,
  name,
  skeleton = <RowSkeletons rowCount={2} />,
  emptyContent,
  loadOlderButtonId,
  children,
}: {
  list: PagedList<Row>
  // What "Can't load …" ends on.
  name: string
  skeleton?: ReactNode
  emptyContent: ReactNode
  loadOlderButtonId: string
  children(rows: Row[]): ReactNode
}) {
  return (
    <>
      <LoadState name={name} loadError={list.loadError} neverLoaded={list.rows === null} skeleton={skeleton} onRetry={list.reloadShownRows} />
      {list.rows?.length === 0 ? emptyContent : null}
      {list.rows?.length ? children(list.rows) : null}
      <LoadOlderButton id={loadOlderButtonId} list={list} />
    </>
  )
}

export function RowSkeletons({ rowCount, className }: { rowCount: number; className?: string }) {
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {Array.from({ length: rowCount }, (_, rowIndex) => (
        <Skeleton key={rowIndex} className="h-16 w-full rounded-2xl" />
      ))}
    </div>
  )
}

// A bordered row that opens its drawer.
export function OpenableRowCard({ testId, onOpen, children }: { testId: string; onOpen(): void; children: ReactNode }) {
  return (
    <Item asChild variant="outline" className="min-h-16 rounded-2xl">
      <button type="button" data-testid={testId} onClick={onOpen} className="w-full text-left">
        {children}
      </button>
    </Item>
  )
}

// One full-width 44 px tap that reads the next page, the API's error under it. Nothing once every page is shown.
export function LoadOlderButton({
  id,
  list,
}: {
  id: string
  list: Pick<PagedList<unknown>, "hasOlderRows" | "olderRowsAreLoading" | "olderRowsLoadError" | "loadOlderRows">
}) {
  if (!list.hasOlderRows) return null
  return (
    <div className="mt-3 flex flex-col gap-2">
      <Button id={id} type="button" variant="outline" disabled={list.olderRowsAreLoading} className={cn(touchTargetButtonClassName, "w-full")} onClick={list.loadOlderRows}>
        {list.olderRowsAreLoading ? <Spinner /> : <ChevronDown />} Load older
      </Button>
      {list.olderRowsLoadError ? <p className="text-center text-sm text-destructive">Can't load older: {list.olderRowsLoadError}</p> : null}
    </div>
  )
}

// The invoices a quantity link's payers or a schedule made, in that one's drawer: a page at a time, each row opening
// its payer page in a new tab. Keyed by the link or schedule: another one's drawer starts from an empty list.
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
  describeRow(invoice: AccountInvoice): { title: string; line: string | null }
}) {
  const invoiceList = usePagedList<AccountInvoice>(invoicesPath, reloadCount)
  return (
    <PagedListView
      list={invoiceList}
      name={listName}
      skeleton={<Skeleton className="h-14 w-full rounded-2xl" />}
      emptyContent={<p className="px-1 py-3 text-sm text-muted-foreground">{emptyText}</p>}
      loadOlderButtonId={`load_older_${listId}_button`}
    >
      {(invoices) => (
        <ItemGroup id={listId} className="gap-0 rounded-2xl border">
          {invoices.map((invoice) => {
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
      )}
    </PagedListView>
  )
}

const statusLabels: Record<InvoiceStatus, string> = {
  // "Unpaid", not "Open": the toast's action button sits beside the badges.
  awaiting_asset: "Unpaid",
  awaiting_payment: "Unpaid",
  confirming: "Confirming",
  underpaid: "Underpaid",
  paid: "Paid",
  overpaid: "Overpaid",
  expired: "Expired",
  cancelled: "Cancelled",
}

const statusClassNames: Partial<Record<InvoiceStatus, string>> = {
  paid: "bg-success/15 text-success",
  overpaid: "bg-success/15 text-success",
  confirming: "bg-foreground/10 text-foreground",
  underpaid: "bg-warning/15 text-warning",
}

// `paymentIsSeen`: money is on its way and not counted yet (the invoice's `is_payment_seen`), so the badge says what the
// payer page already says instead of "Unpaid".
export function InvoiceStatusBadge({ invoiceStatus, paymentIsSeen = false }: { invoiceStatus: InvoiceStatus; paymentIsSeen?: boolean }) {
  if (statusIsUnpaid(invoiceStatus) && paymentIsSeen) return <RowBadge className={statusClassNames.confirming}>Seen</RowBadge>
  return <RowBadge className={statusClassNames[invoiceStatus]}>{statusLabels[invoiceStatus] ?? invoiceStatus}</RowBadge>
}

export function RowBadge({ className, children }: { className: string | undefined; children: ReactNode }) {
  return (
    <Badge variant="secondary" className={cn("h-6 rounded-full px-2.5", className)}>
      {children}
    </Badge>
  )
}
