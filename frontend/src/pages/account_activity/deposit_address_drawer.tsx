// One customer's deposit address in a drawer: the address to copy, where its money goes, and its newest payments (100 at
// most). An address has no off switch: every final payment to it is counted.
import { AnimatePresence, motion } from "motion/react"

import { LoadProblem } from "@/components/load_problem"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { Item, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { useAccountResource } from "@/hooks/use_account_resource"
import { buildExplorerTransactionUrl, formatDecimalForDisplay, formatFiatAmount, shortenHexString } from "@/lib/amount_formatting"
import type { DepositAddress, DepositAddressPayment } from "@/lib/api_types"
import { popSpring } from "@/lib/motion_presets"
import { formatShortTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"
import { DepositAddressHeldUpBadge } from "@/pages/account_activity/deposit_address_held_up_badge"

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

export function DepositAddressDrawer({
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
      <LoadProblem name="the payments" loadError={loadError} neverLoaded={addressDetail === null} onRetry={() => void reload()} />
      {addressDetail ? (
        addressDetail.payments.length === 0 ? (
          <p className="px-1 py-3 text-sm text-muted-foreground">Nothing yet.</p>
        ) : (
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
        )
      ) : loadError ? null : (
        <Skeleton className="h-14 w-full rounded-2xl" />
      )}
    </div>
  )
}
