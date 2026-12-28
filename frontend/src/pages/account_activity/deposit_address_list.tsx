// `/activity`'s "Customers" tab: the account's deposit addresses, one per customer its server made through the API, each
// row the customer reference, what it received in USD and, when a sweep of its money failed, "Held up".
import { ChevronRight } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { useState } from "react"

import { LoadState } from "@/components/load_state"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { useAccountResource } from "@/hooks/use_account_resource"
import type { PagedList } from "@/hooks/use_paged_list"
import { buildExplorerTransactionUrl, formatDecimalForDisplay, formatFiatAmount, shortenHexString } from "@/lib/amount_formatting"
import type { DepositAddress, DepositAddressPayment } from "@/lib/api_types"
import { cn } from "@/lib/class_names"
import { popSpring } from "@/lib/motion_presets"
import { formatShortTime } from "@/lib/time_formatting"
import { OpenableRowCard, PagedListView, RowBadge } from "@/pages/account_activity/account_list_parts"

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

// One customer's deposit address in a drawer: the address to copy, where its money goes, and its newest payments (100 at
// most). An address has no off switch: every final payment to it is counted.
const uncreditedReasonTexts: Record<NonNullable<DepositAddressPayment["uncredited_reason"]>, string> = {
  wrong_coin: "Not counted: a coin this address doesn't take. Sent to your wallet anyway.",
}

function describeDepositAddressPaymentLine(payment: DepositAddressPayment): string {
  return [
    formatShortTime(payment.created_at),
    payment.from_address ? `from ${shortenHexString(payment.from_address)}` : "",
    payment.uncredited_reason ? uncreditedReasonTexts[payment.uncredited_reason] : "",
  ]
    .filter(Boolean)
    .join(" · ")
}

function DepositAddressDrawer({
  depositAddress,
  reloadCount,
  onClose,
}: {
  depositAddress: DepositAddress | null
  // Changes when an account event arrives, so the open drawer's payments follow.
  reloadCount: number
  onClose(): void
}) {
  return (
    <Drawer open={depositAddress !== null} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DrawerContent className="sm:mx-auto sm:max-w-[440px]">
        {/* Keyed by address: another customer's drawer shows nothing of this one's, an error included. */}
        {depositAddress ? <DepositAddressDetail key={depositAddress.id} depositAddress={depositAddress} reloadCount={reloadCount} /> : null}
      </DrawerContent>
    </Drawer>
  )
}

function DepositAddressDetail({ depositAddress, reloadCount }: { depositAddress: DepositAddress; reloadCount: number }) {
  const { resource: addressDetail, loadError, reload } = useAccountResource<DepositAddress>(
    `/api/v1/deposit-addresses/${encodeURIComponent(depositAddress.id)}`,
    reloadCount,
  )
  const shownAddress = addressDetail ?? depositAddress
  return (
    <div className="mx-auto w-full max-w-[440px] overflow-y-auto px-5 pb-6">
      <DrawerHeader className="items-start px-0 pt-5 text-left md:text-left">
        <div className="flex w-full items-center justify-between gap-3">
          <DrawerTitle className="min-w-0 truncate text-2xl font-semibold tracking-tight">{shownAddress.customer_reference}</DrawerTitle>
          <DepositAddressHeldUpBadge depositAddress={shownAddress} />
        </div>
        <DrawerDescription className="text-[15px] tabular-nums">
          {formatFiatAmount(shownAddress.total_received_usd, "USD")} received · {shownAddress.asset_symbols.join(", ")} {shownAddress.chain ? `on ${shownAddress.chain.name}` : "on a network that is switched off"}
        </DrawerDescription>
      </DrawerHeader>
      <TapToCopyButton
        id="deposit_address_copy_button"
        textToCopy={shownAddress.address}
        accessibleLabel="Copy the deposit address"
        className="rounded-xl border px-3.5 py-3 text-left font-mono text-[15px] break-all"
      >
        {shownAddress.address}
      </TapToCopyButton>
      <p className="mt-2 px-1 text-sm text-muted-foreground">
        Goes to <span className="font-mono">{shortenHexString(shownAddress.destination_address)}</span>, the payout address it was made with.
      </p>
      {shownAddress.is_sweep_blocked ? (
        <p className="mt-2 px-1 text-sm text-destructive">Sending its money to your wallet failed. The operator moves it by hand.</p>
      ) : null}
      <Separator className="my-4" />
      <h2 className="mb-2 px-1 text-sm font-medium text-muted-foreground">Payments</h2>
      <LoadState
        name="the payments"
        loadError={loadError}
        neverLoaded={addressDetail === null}
        skeleton={<Skeleton className="h-14 w-full rounded-2xl" />}
        onRetry={() => void reload()}
      />
      {addressDetail?.payments.length === 0 ? <p className="px-1 py-3 text-sm text-muted-foreground">Nothing yet.</p> : null}
      {addressDetail?.payments.length ? (
        <ItemGroup id="deposit_address_payment_list" className="gap-0 rounded-2xl border">
          <AnimatePresence initial={false}>
            {addressDetail.payments.map((payment) => (
              <motion.div key={payment.id} layout initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} transition={popSpring}>
                <Item asChild size="sm" className="min-h-14 rounded-none border-b-border">
                  <a
                    href={payment.transaction_hash && shownAddress.chain ? buildExplorerTransactionUrl(shownAddress.chain.explorer_url, payment.transaction_hash) : undefined}
                    target="_blank"
                    rel="noopener noreferrer"
                    data-testid="deposit_address_payment_row"
                  >
                    <ItemContent className="min-w-0">
                      <ItemTitle className={cn("tabular-nums", !payment.is_credited && "text-muted-foreground")}>
                        {payment.amount === null ? null : `${formatDecimalForDisplay(payment.amount)} `}
                        {payment.asset_symbol}
                        {payment.is_credited && payment.value_usd ? <span className="font-normal text-muted-foreground"> · {formatFiatAmount(payment.value_usd, "USD")}</span> : null}
                      </ItemTitle>
                      <ItemDescription className="line-clamp-2">{describeDepositAddressPaymentLine(payment)}</ItemDescription>
                    </ItemContent>
                  </a>
                </Item>
              </motion.div>
            ))}
          </AnimatePresence>
        </ItemGroup>
      ) : null}
    </div>
  )
}

// "Held up" on a customer address while a sweep of its money failed and the operator moves it by hand; nothing
// otherwise, since an address is always on.
function DepositAddressHeldUpBadge({ depositAddress }: { depositAddress: DepositAddress }) {
  if (!depositAddress.is_sweep_blocked) return null
  return <RowBadge className="bg-destructive/15 text-destructive">Held up</RowBadge>
}
