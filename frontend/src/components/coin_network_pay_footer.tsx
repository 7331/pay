// The coin choice's footer on `/i/` and `/l/`: the forward button names the coin, its amount and the network ("Pay 5.00
// USDC on Polygon"), and that one tap is the payer's confirmation of coin and network before the address shows. Under
// it "Back" while the pick can still change, else the screen's own back. It sticks to the bottom once a coin is picked.
import { ArrowLeft } from "lucide-react"
import type { ReactNode } from "react"

import { ErrorAlert } from "@/components/error_alert"
import { NetworkDelayedAlert } from "@/components/network_delayed_alert"
import { RiseInEntrance } from "@/components/rise_in_entrance"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { formatAmountToSendForDisplay } from "@/lib/amount_formatting"
import type { PaymentOption } from "@/lib/api_types"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { readPayerStrings } from "@/lib/payer_language"
import { cn } from "@/lib/class_names"

export function CoinNetworkPayFooter({
  option: { asset, chain, amount },
  footnoteText,
  errorMessage,
  isCommitting,
  payButtonIsDisabled,
  onPay,
  onBack,
  backWhenNothingToDeselect,
}: {
  option: PaymentOption
  footnoteText: string
  errorMessage: string
  isCommitting: boolean
  payButtonIsDisabled: boolean
  onPay(): void
  // Null once the coin is fixed: nothing left to deselect.
  onBack: (() => void) | null
  // The back slot's other use when there is nothing to deselect (the payer page's "Back to shop").
  backWhenNothingToDeselect?: ReactNode
}) {
  const payerStrings = readPayerStrings()
  const payButtonText = amount
    ? payerStrings.payAmountOnChain(formatAmountToSendForDisplay(amount), asset.symbol, chain.name)
    : payerStrings.payWithCoinOnChain(asset.symbol, chain.name)
  return (
    <RiseInEntrance className="flex flex-col gap-2">
      <NetworkDelayedAlert chain={chain} />
      <ErrorAlert>{errorMessage}</ErrorAlert>
      <Button
        id="pay_with_coin_button"
        className={cn(primaryActionButtonClassName, "h-auto min-h-13 w-full py-3 whitespace-normal")}
        disabled={isCommitting || payButtonIsDisabled}
        onClick={onPay}
      >
        {isCommitting ? <Spinner /> : null}
        {payButtonText}
      </Button>
      <p data-testid="coin_choice_footnote" className="text-center text-[13px] text-muted-foreground">
        {footnoteText}
      </p>
      {onBack ? (
        <Button id="coin_choice_back_button" variant="ghost" className={cn(touchTargetButtonClassName, "w-full")} disabled={isCommitting} onClick={onBack}>
          <ArrowLeft /> {payerStrings.back}
        </Button>
      ) : (
        backWhenNothingToDeselect
      )}
    </RiseInEntrance>
  )
}
