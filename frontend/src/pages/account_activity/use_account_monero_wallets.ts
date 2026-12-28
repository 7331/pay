// The account's Monero wallets for `/activity`'s Needs you, read again after live events: a wallet whose run of unpaid
// subaddresses reached the lookahead warning asks for the wider lookahead until the receiver taps "I set it". Only while
// `/chains` lists a Monero chain. A load failure shows nothing: the invoice list already says when the API is down.
import { useCallback, useEffect, useRef, useState } from "react"

import { useChainList } from "@/hooks/use_chain_list"
import type { AccountMoneroWallet } from "@/lib/api_types"
import { confirmMoneroLookahead, readEveryMoneroWallet } from "@/lib/monero_wallet_settings"

export function useAccountMoneroWallets(liveReloadCount: number) {
  const [moneroWallets, setMoneroWallets] = useState<AccountMoneroWallet[]>([])
  const { chains } = useChainList()
  const moneroChainIsEnabled = chains?.some((chain) => chain.kind === "monero") ?? false

  // Counts reads and confirmations: a read's reply is dropped once anything newer began or was confirmed.
  const newestChangeNumber = useRef(0)
  useEffect(() => {
    if (!moneroChainIsEnabled) return
    newestChangeNumber.current += 1
    const changeNumber = newestChangeNumber.current
    readEveryMoneroWallet().then(
      ({ moneroWallets: loadedMoneroWallets }) => {
        if (changeNumber === newestChangeNumber.current) setMoneroWallets(loadedMoneroWallets)
      },
      (loadFailure: unknown) => console.warn("Couldn't load the Monero wallets for Needs you.", loadFailure),
    )
  }, [liveReloadCount, moneroChainIsEnabled])

  // Throws the API's error for the caller to show.
  const confirmWidenedLookahead = useCallback(async (chainId: string) => {
    const { wallet: updatedWallet } = await confirmMoneroLookahead(chainId)
    newestChangeNumber.current += 1
    if (updatedWallet) {
      setMoneroWallets((currentWallets) => currentWallets.map((moneroWallet) => (moneroWallet.chain_id === chainId ? updatedWallet : moneroWallet)))
    }
  }, [])

  return { moneroWalletsNeedingLookahead: moneroWallets.filter((moneroWallet) => moneroWallet.has_lookahead_warning), confirmWidenedLookahead }
}
