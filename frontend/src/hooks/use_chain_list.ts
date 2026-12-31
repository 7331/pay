// GET /api/v1/chains, once per page load: the chains and their coins in the server's order. An empty list is an answer
// too: a server can run with no network turned on.
import { useEffect, useState } from "react"

import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountSession, ChainAsset, ChainListResponse, ListedChain } from "@/lib/api_types"

let chainListRequest: Promise<ListedChain[]> | null = null

function loadChainListOnce(): Promise<ListedChain[]> {
  chainListRequest ??= fetchApiJson<ChainListResponse>("/api/v1/chains")
    .then(({ items }) => items)
    .catch((failure: unknown) => {
      chainListRequest = null
      throw failure
    })
  return chainListRequest
}

export function useChainList() {
  const [chains, setChains] = useState<ListedChain[] | null>(null)
  const [chainLoadError, setChainLoadError] = useState("")
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let isCurrent = true
    loadChainListOnce()
      .then((loadedChains) => {
        if (!isCurrent) return
        setChains(loadedChains)
      })
      .catch((loadError) => isCurrent && setChainLoadError(describeError(loadError)))
    return () => {
      isCurrent = false
    }
  }, [attempt])
  function retryChainList() {
    setChainLoadError("")
    setAttempt((current) => current + 1)
  }
  return { chains, chainLoadError, retryChainList }
}

const chainStatusReadIntervalMilliseconds = 60_000

// Each network's status by its id, read again every minute while watched, since the list above is read only once. Empty
// until the first answer; a failed read keeps the last one.
export function useChainStatuses({ isWatching }: { isWatching: boolean }): Record<string, ListedChain["status"]> {
  const [statusesByChainID, setStatusesByChainID] = useState<Record<string, ListedChain["status"]>>({})
  useEffect(() => {
    if (!isWatching) return undefined
    let isCurrent = true
    async function readStatuses() {
      if (document.hidden) return
      try {
        const { items } = await fetchApiJson<ChainListResponse>("/api/v1/chains")
        if (isCurrent) setStatusesByChainID(Object.fromEntries(items.map((chain) => [chain.id, chain.status])))
      } catch (readFailure) {
        console.warn("Couldn't read whether the networks work.", readFailure)
      }
    }
    void readStatuses()
    const readTimer = window.setInterval(() => void readStatuses(), chainStatusReadIntervalMilliseconds)
    return () => {
      isCurrent = false
      window.clearInterval(readTimer)
    }
  }, [isWatching])
  return statusesByChainID
}

// The chains this maker can make a link on. Signed out every EVM chain; signed in those with accepted coins, so not one
// the account turned off (it accepts none) nor a Monero chain it has no wallet on (null).
export function listChainsForMaker(chains: ListedChain[] | null, accountSession: AccountSession | null): ListedChain[] | null {
  if (chains === null) return null
  if (accountSession === null) return chains.filter((chain) => chain.kind === "evm")
  return chains.filter((chain) => Boolean(accountSession.chain_settings[chain.id]?.accepted_assets?.length))
}

// The networks a new link starts on: every EVM network the maker can use (the payer picks one), else the first the maker
// can use (a deployment with only Monero).
export function pickStartingNetworks(offeredNetworks: ListedChain[]): ListedChain[] {
  const evmNetworks = offeredNetworks.filter((network) => network.kind === "evm")
  return evmNetworks.length > 0 ? evmNetworks : offeredNetworks.slice(0, 1)
}

// Every coin the networks list, one per symbol, in the server's order (the first network's entry names it): what a link
// can be priced in.
export function listCoinsAcrossNetworks(networks: ListedChain[]): ChainAsset[] {
  const coinsBySymbol = new Map<string, ChainAsset>()
  for (const network of networks) {
    for (const asset of network.assets) if (!coinsBySymbol.has(asset.symbol)) coinsBySymbol.set(asset.symbol, asset)
  }
  return [...coinsBySymbol.values()]
}

// The coins one network starts with ticked: the account's saved ones for it, else the network's defaults.
function listNetworkStartingSymbols(network: ListedChain, accountSession: AccountSession | null): string[] {
  return accountSession?.chain_settings[network.id]?.accepted_assets ?? network.default_accepted_assets
}

// The coins ticked on one network, so USDC can be accepted on Polygon alone: the maker's own ticks there, else its saved or default coins, only those it lists, and
// never none (the first coin it lists stands in). Each network keeps its own list; nothing is merged across networks.
export function readNetworkAcceptedSymbols(
  network: ListedChain,
  { pickedSymbolsByNetworkId, accountSession }: { pickedSymbolsByNetworkId: Record<string, string[]>; accountSession: AccountSession | null },
): string[] {
  const wantedSymbols = pickedSymbolsByNetworkId[network.id] ?? listNetworkStartingSymbols(network, accountSession)
  const listedWantedSymbols = network.assets.map((asset) => asset.symbol).filter((assetSymbol) => wantedSymbols.includes(assetSymbol))
  return listedWantedSymbols.length > 0 ? listedWantedSymbols : network.assets.slice(0, 1).map((asset) => asset.symbol)
}

// The networks that list a coin: a coin-priced link goes only to these.
export function listNetworksOfferingSymbol(networks: ListedChain[], assetSymbol: string): ListedChain[] {
  return networks.filter((network) => network.assets.some((asset) => asset.symbol === assetSymbol))
}
