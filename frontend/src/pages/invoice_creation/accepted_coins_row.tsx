// "Accept" on `/` as one tappable row of the ticked coins and networks. A tap opens a sheet with the network toggles when
// there are several (the payer picks the network, so every EVM network starts ticked; Monero stands alone) and one coin
// picker per ticked network, so USDC can be accepted on Polygon alone. A coin-priced invoice is paid in that coin only,
// so the sheet's coin toggles are locked.
import { ChevronRight } from "lucide-react"
import { useEffect, useRef, useState } from "react"

import { AcceptedCoinPicker } from "@/components/accepted_coin_picker"
import { CoinLogo } from "@/components/coin_logo"
import { ResponsiveSheet } from "@/components/responsive_sheet"
import { Button } from "@/components/ui/button"
import { Toggle } from "@/components/ui/toggle"
import type { ListedChain } from "@/lib/api_types"
import { primaryActionButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"

const logosShownInRow = 4
const lastNetworkMessageMilliseconds = 2400

export function AcceptedCoinsRow({
  makerNetworks,
  acceptingNetworks,
  onSelectedNetworksChange,
  onNetworkAcceptedSymbolsChange,
  lockedToSymbol,
}: {
  makerNetworks: ListedChain[]
  acceptingNetworks: { network: ListedChain; symbols: string[] }[]
  onSelectedNetworksChange(nextNetworks: ListedChain[]): void
  onNetworkAcceptedSymbolsChange(networkId: string, nextSymbols: string[]): void
  lockedToSymbol: string | null
}) {
  const [coinSheetIsOpen, setCoinSheetIsOpen] = useState(false)
  const [showsLastNetworkMessage, setShowsLastNetworkMessage] = useState(false)
  const lastNetworkMessageTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(lastNetworkMessageTimer.current), [])
  const choosesNetworks = makerNetworks.length > 1
  const acceptedSymbols = [...new Set(acceptingNetworks.flatMap(({ symbols }) => symbols))]
  const listedCoins = makerNetworks.flatMap((network) => network.assets)
  const shownCoins = acceptedSymbols
    .slice(0, logosShownInRow)
    .map((symbol) => listedCoins.find((asset) => asset.symbol === symbol))
    .filter((asset) => asset !== undefined)
  // Equal ticks everywhere read "on Polygon, Arbitrum"; differing ones say which coins sit on which network.
  const everyNetworkAcceptsTheSame = new Set(acceptingNetworks.map(({ symbols }) => symbols.join())).size === 1
  const networksSummary = everyNetworkAcceptsTheSame
    ? `on ${acceptingNetworks.map(({ network }) => network.name).join(", ")}`
    : acceptingNetworks.map(({ network, symbols }) => `${network.name}: ${symbols.join(", ")}`).join(" · ")

  function isSelected(network: ListedChain) {
    return acceptingNetworks.some((choice) => choice.network.id === network.id)
  }

  function changeNetwork(tappedNetwork: ListedChain, { isPressed }: { isPressed: boolean }) {
    // Keep EVM networks in the server's order. Monero and coin-priced links each stand alone.
    const takesSeveral = lockedToSymbol === null && tappedNetwork.kind === "evm"
    const nextNetworks = makerNetworks.filter((network) => {
      if (network.id === tappedNetwork.id) return isPressed
      return takesSeveral && network.kind === "evm" && isSelected(network)
    })
    if (nextNetworks.length > 0) {
      setShowsLastNetworkMessage(false)
      onSelectedNetworksChange(nextNetworks)
      return
    }
    window.clearTimeout(lastNetworkMessageTimer.current)
    setShowsLastNetworkMessage(true)
    lastNetworkMessageTimer.current = window.setTimeout(() => setShowsLastNetworkMessage(false), lastNetworkMessageMilliseconds)
  }

  return (
    <>
      <button
        id="accepted_coins_button"
        type="button"
        aria-label={`Accept ${acceptedSymbols.join(", ")}${choosesNetworks ? ` (${networksSummary})` : ""}`}
        onClick={() => setCoinSheetIsOpen(true)}
        className={cn(
          "flex min-h-12 w-full items-center gap-3 rounded-xl border border-input px-3 py-1.5 text-left text-[15px] font-medium outline-none",
          "transition-colors hover:bg-muted/60 focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
        )}
      >
        <span aria-hidden="true" className="flex shrink-0 -space-x-2">
          {shownCoins.map((asset) => (
            <CoinLogo key={asset.symbol} asset={asset} className="size-7 ring-2 ring-background" />
          ))}
        </span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span id="accepted_coins_summary" className="truncate">
            {acceptedSymbols.join(", ")}
          </span>
          {choosesNetworks ? (
            <span id="accepted_networks_summary" className="truncate text-xs font-normal text-muted-foreground">
              {networksSummary}
            </span>
          ) : null}
        </span>
        <ChevronRight aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
      </button>
      <ResponsiveSheet isOpen={coinSheetIsOpen} onOpenChange={setCoinSheetIsOpen} title="Accept" sheetId="accepted_coins_sheet">
        {choosesNetworks ? (
          <div className="mb-5 flex flex-col gap-2">
            <div className="flex flex-wrap gap-2" role="group" aria-label="Networks the payer may use">
              {makerNetworks.map((network) => (
                <Toggle
                  key={network.id}
                  data-testid={`accepted_network_toggle_${network.id}`}
                  variant="outline"
                  pressed={isSelected(network)}
                  onPressedChange={(isPressed) => changeNetwork(network, { isPressed })}
                  aria-label={`Accept payments on ${network.name}`}
                  className="h-11 rounded-full px-4 text-[15px] font-medium data-[state=off]:text-muted-foreground data-[state=on]:border-foreground data-[state=on]:bg-transparent"
                >
                  {network.name}
                </Toggle>
              ))}
            </div>
            <p id="accepted_network_last_message" role="status" aria-live="polite" className="text-sm text-destructive">
              {showsLastNetworkMessage ? "Keep at least one network." : ""}
            </p>
          </div>
        ) : null}
        <div className="flex flex-col gap-5">
          {acceptingNetworks.map(({ network, symbols }) => (
            <div key={network.id} className="flex flex-col gap-2">
              {acceptingNetworks.length > 1 ? <p className="px-1 text-sm font-medium text-muted-foreground">{network.name}</p> : null}
              <AcceptedCoinPicker
                network={network}
                isOneOfSeveral={acceptingNetworks.length > 1}
                acceptedSymbols={symbols}
                onAcceptedSymbolsChange={(nextSymbols) => onNetworkAcceptedSymbolsChange(network.id, nextSymbols)}
                lockedToSymbol={lockedToSymbol}
              />
            </div>
          ))}
        </div>
        <Button
          id="accepted_coins_done_button"
          type="button"
          variant="secondary"
          className={cn(primaryActionButtonClassName, "mt-4 w-full")}
          onClick={() => setCoinSheetIsOpen(false)}
        >
          Done
        </Button>
      </ResponsiveSheet>
    </>
  )
}
