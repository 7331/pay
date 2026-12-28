// `/activity`'s "Customers" tab: the account's deposit addresses, one per customer its server made through the API, each
// row the customer reference, what it received in USD and, when a sweep of its money failed, "Held up".
import { ChevronRight } from "lucide-react"
import { useState } from "react"

import { LoadProblem } from "@/components/load_problem"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { formatFiatAmount, shortenHexString } from "@/lib/amount_formatting"
import type { PagedList } from "@/hooks/use_paged_list"
import type { DepositAddress } from "@/lib/api_types"
import { formatShortTime } from "@/lib/time_formatting"
import { LoadOlderButton } from "@/pages/account_activity/load_older_button"
import { DepositAddressDrawer } from "@/pages/account_activity/deposit_address_drawer"
import { DepositAddressHeldUpBadge } from "@/pages/account_activity/deposit_address_held_up_badge"

export function AccountDepositAddressList({ depositAddressList, liveReloadCount }: { depositAddressList: PagedList<DepositAddress>; liveReloadCount: number }) {
  const { rows: depositAddresses } = depositAddressList
  const [openedAddressId, setOpenedAddressId] = useState<string | null>(null)
  const openedAddress = depositAddresses?.find((depositAddress) => depositAddress.id === openedAddressId) ?? null

  return (
    <>
      <LoadProblem name="customer addresses" loadError={depositAddressList.loadError} neverLoaded={depositAddressList.rows === null} onRetry={depositAddressList.reloadShownRows} />
      {depositAddresses === null && !depositAddressList.loadError ? (
        <div className="flex flex-col gap-2">
          {[0, 1].map((placeholderIndex) => (
            <Skeleton key={placeholderIndex} className="h-16 w-full rounded-2xl" />
          ))}
        </div>
      ) : depositAddresses === null ? null : depositAddresses.length === 0 ? (
        <Empty>
          <EmptyHeader>
            <EmptyTitle>No customer addresses yet</EmptyTitle>
            <EmptyDescription>
              Your server makes one per customer with an API token. See <a className="underline underline-offset-4" href="/docs#deposit-addresses">the docs</a>.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <ItemGroup id="deposit_address_list" className="gap-2">
          {depositAddresses.map((depositAddress) => (
            <Item key={depositAddress.id} asChild variant="outline" className="min-h-16 rounded-2xl">
              <button type="button" data-testid="deposit_address_row" onClick={() => setOpenedAddressId(depositAddress.id)} className="w-full text-left">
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
              </button>
            </Item>
          ))}
        </ItemGroup>
      )}
      <LoadOlderButton id="load_older_deposit_addresses_button" list={depositAddressList} />
      <DepositAddressDrawer
        depositAddress={openedAddress}
        reloadCount={liveReloadCount}
        onClose={() => setOpenedAddressId(null)}
      />
    </>
  )
}
