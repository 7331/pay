// GET /api/v1/chains, once per page load: the chains and their coins in the server's order.
import { useEffect, useState } from "react"

import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountSession, ChainAsset, ChainListResponse, ListedChain } from "@/lib/api_types"

let chainListRequest: Promise<ListedChain[]> | null = null

function loadChainListOnce(): Promise<ListedChain[]> {
  chainListRequest ??= fetchApiJson<ChainListResponse>("/api/v1/chains").then((response) => response.items)
  chainListRequest.catch(() => {
    chainListRequest = null
  })
  return chainListRequest
}

export function useChainList(): { chains: ListedChain[] | null; chainLoadError: string } {
  const [chains, setChains] = useState<ListedChain[] | null>(null)
  const [chainLoadError, setChainLoadError] = useState("")
  useEffect(() => {
    let isCurrent = true
    loadChainListOnce()
      .then((loadedChains) => {
        if (!isCurrent) return
        if (loadedChains.length === 0) setChainLoadError("No chain can take invoices yet.")
        setChains(loadedChains)
      })
      .catch((loadError) => isCurrent && setChainLoadError(describeError(loadError)))
    return () => {
      isCurrent = false
    }
  }, [])
  return { chains, chainLoadError }
}

// The chains this maker can make a link on: every EVM chain, and a Monero chain only for an account with a Monero
// wallet on it, which is exactly when the session has accepted coins for that chain.
export function listChainsForMaker(chains: ListedChain[] | null, accountSession: AccountSession | null): ListedChain[] | null {
  if (chains === null) return null
  return chains.filter((chain) => chain.kind === "evm" || Boolean(accountSession?.chain_settings[chain.id]?.accepted_assets))
}

// The networks a new link starts on: every EVM network the maker can use (the payer picks one), else the first the maker
// can use (a deployment with only Monero).
export function pickStartingNetworkIds(makerChains: ListedChain[] | null): string[] {
  if (!makerChains) return []
  const evmChainIds = makerChains.filter((chain) => chain.kind === "evm").map((chain) => chain.id)
  return evmChainIds.length > 0 ? evmChainIds : makerChains.slice(0, 1).map((chain) => chain.id)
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
  pickedSymbolsByNetworkId: Record<string, string[]>,
  accountSession: AccountSession | null,
): string[] {
  const wantedSymbols = pickedSymbolsByNetworkId[network.id] ?? listNetworkStartingSymbols(network, accountSession)
  const listedWantedSymbols = network.assets.map((asset) => asset.symbol).filter((assetSymbol) => wantedSymbols.includes(assetSymbol))
  return listedWantedSymbols.length > 0 ? listedWantedSymbols : network.assets.slice(0, 1).map((asset) => asset.symbol)
}

// The networks that list a coin: a coin-priced link goes only to these.
export function listNetworksOfferingSymbol(networks: ListedChain[], assetSymbol: string): ListedChain[] {
  return networks.filter((network) => network.assets.some((asset) => asset.symbol === assetSymbol))
}
