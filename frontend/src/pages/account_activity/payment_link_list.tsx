// `/activity`'s "Links" tab: the account's quantity links (loaded by the page), each row "Sold 3 of 10", and a drawer per
// link with its payers and "Close link".
import { ChevronRight } from "lucide-react"
import { useState } from "react"

import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import type { PagedList } from "@/hooks/use_paged_list"
import type { AccountPaymentLink } from "@/lib/api_types"
import { OpenableRowCard, PagedListView } from "@/pages/account_activity/paged_list_view"
import { describePaymentLinkAmount, describePaymentLinkSales } from "@/pages/account_activity/payment_link_descriptions"
import { PaymentLinkDrawer } from "@/pages/account_activity/payment_link_drawer"
import { PaymentLinkStatusBadge } from "@/pages/account_activity/payment_link_status_badge"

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
                    {describePaymentLinkAmount(paymentLink)} <span className="font-normal text-muted-foreground">× {paymentLink.quantity}</span>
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
