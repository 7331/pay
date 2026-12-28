// `/activity`'s "Customers" tab: the account's deposit addresses, one per customer its server made through the API, each
// row the customer reference, what it received in USD and, when a sweep of its money failed, "Held up".
import { ChevronRight } from "lucide-react"
import { useState } from "react"

import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { formatFiatAmount, shortenHexString } from "@/lib/amount_formatting"
import type { PagedList } from "@/hooks/use_paged_list"
import type { DepositAddress } from "@/lib/api_types"
import { formatShortTime } from "@/lib/time_formatting"
import { OpenableRowCard, PagedListView } from "@/pages/account_activity/paged_list_view"
import { DepositAddressDrawer } from "@/pages/account_activity/deposit_address_drawer"
import { DepositAddressHeldUpBadge } from "@/pages/account_activity/deposit_address_held_up_badge"

export function AccountDepositAddressList({ depositAddressList, liveReloadCount }: { depositAddressList: PagedList<DepositAddress>; liveReloadCount: number }) {
  const [openedAddressId, setOpenedAddressId] = useState<string | null>(null)
  const openedAddress = depositAddressList.rows?.find((depositAddress) => depositAddress.id === openedAddressId) ?? null

  return (
    <>
      <PagedListView
        list={depositAddressList}
        name="customer addresses"
        loadOlderButtonId="load_older_deposit_addresses_button"
        emptyContent={
          <Empty>
            <EmptyHeader>
              <EmptyTitle>No customer addresses yet</EmptyTitle>
              <EmptyDescription>
                Your server makes one per customer with an API token. See <a className="underline underline-offset-4" href="/docs#deposit-addresses">the docs</a>.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
      >
        {(shownRows) => (
          <ItemGroup id="deposit_address_list" className="gap-2">
            {shownRows.map((depositAddress) => (
              <OpenableRowCard key={depositAddress.id} testId="deposit_address_row" onOpen={() => setOpenedAddressId(depositAddress.id)}>
                <ItemContent className="min-w-0">
                  <ItemTitle className="block w-full truncate">{depositAddress.customer_reference}</ItemTitle>
                  <ItemDescription className="truncate tabular-nums">
                    {[
                      shortenHexString(depositAddress.address),
                      depositAddress.chain?.name ?? "network switched off",
                      depositAddress.last_payment_at ? `paid ${formatShortTime(depositAddress.last_payment_at)}` : "",
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </ItemDescription>
                </ItemContent>
                <ItemActions className="flex-col items-end gap-1">
                  <span className="font-medium tabular-nums">{formatFiatAmount(depositAddress.total_received_usd, "USD")}</span>
                  <DepositAddressHeldUpBadge depositAddress={depositAddress} />
                </ItemActions>
                <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
              </OpenableRowCard>
            ))}
          </ItemGroup>
        )}
      </PagedListView>
      <DepositAddressDrawer
        depositAddress={openedAddress}
        reloadCount={liveReloadCount}
        onClose={() => setOpenedAddressId(null)}
      />
    </>
  )
}
