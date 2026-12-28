// What the creating tab carries from `/` to the invoice it just made: "Create link" navigates to
// `/i/{id}` with this in the history entry's state (react-router keeps it in `history.state`), so the address bar is
// the link, a reload of that entry keeps the creator's share overlay and icon, and anyone else opening the link gets
// the plain payer page. Nothing goes to localStorage or sessionStorage.
import { useCallback } from "react"
import { useLocation, useNavigate } from "react-router"

import { useAccountSession } from "@/hooks/use_account_session"
import type { PublicInvoice } from "@/lib/api_types"
import { listOfferedSymbols } from "@/lib/payment_options"

export interface CreatedInvoiceShare {
  linkUrl: string
  amountText: string
  noteText: string
  // Where the money goes and the coins the payer may use, shown on the overlay so a wrong paste is caught before
  // sharing; "Make another" carries the receiver back to the form.
  receiverAddress: string
  acceptedSymbols: string[]
  // The account that made it, null signed out: only that account's form takes the receiver over.
  madeByUsername: string | null
  // The form it came from (`/`), where "Make another" goes.
  madeOnPath: string
  // Set once the creator closes the overlay, so a reload shows the payer view with the share icon, not the overlay.
  shareOverlayWasClosed: boolean
}

interface CreatedInvoiceHistoryState {
  createdInvoiceShare: CreatedInvoiceShare
}

export function buildInvoicePagePath(invoiceId: string): string {
  return `/i/${encodeURIComponent(invoiceId)}`
}

export function readCreatedInvoiceShare(historyState: unknown): CreatedInvoiceShare | null {
  if (historyState === null || typeof historyState !== "object" || !("createdInvoiceShare" in historyState)) return null
  return isCreatedInvoiceShare(historyState.createdInvoiceShare) ? historyState.createdInvoiceShare : null
}

// The browser keeps an entry's state across a site update, so one written in another shape reads as no share: the
// maker then sees the plain page.
function isCreatedInvoiceShare(storedShare: unknown): storedShare is CreatedInvoiceShare {
  if (storedShare === null || typeof storedShare !== "object") return false
  const share: Partial<Record<keyof CreatedInvoiceShare, unknown>> = storedShare
  return (
    [share.linkUrl, share.amountText, share.noteText, share.receiverAddress, share.madeOnPath].every((text) => typeof text === "string") &&
    (share.madeByUsername === null || typeof share.madeByUsername === "string") &&
    Array.isArray(share.acceptedSymbols) &&
    share.acceptedSymbols.every((symbol) => typeof symbol === "string") &&
    typeof share.shareOverlayWasClosed === "boolean"
  )
}

export function buildCreatedInvoiceHistoryState(createdInvoiceShare: CreatedInvoiceShare): CreatedInvoiceHistoryState {
  return { createdInvoiceShare }
}

// "Make another" goes back to the form with the receiver in that entry's state, so the next link pays the same
// address; a plain visit or Back gets a fresh form.
interface MakeAnotherInvoiceHistoryState {
  receiverAddressForNextInvoice: string
  madeByUsername: string | null
}

export function buildMakeAnotherInvoiceHistoryState({ receiverAddress, madeByUsername }: CreatedInvoiceShare): MakeAnotherInvoiceHistoryState {
  return { receiverAddressForNextInvoice: receiverAddress, madeByUsername }
}

// Null for another account's form: its links must not pay the previous account's receiver.
export function readReceiverAddressForNextInvoice(historyState: unknown, username: string | null): string | null {
  if (historyState === null || typeof historyState !== "object" || !("receiverAddressForNextInvoice" in historyState)) return null
  const { receiverAddressForNextInvoice } = historyState
  const madeByUsername = "madeByUsername" in historyState ? historyState.madeByUsername : null
  if (madeByUsername !== null && madeByUsername !== username) return null
  return typeof receiverAddressForNextInvoice === "string" && receiverAddressForNextInvoice ? receiverAddressForNextInvoice : null
}

// Pushes (not replaces) the invoice's entry, so Back returns to the form, fresh.
export function useNavigateToCreatedInvoice() {
  const navigate = useNavigate()
  const { pathname: madeOnPath } = useLocation()
  const madeByUsername = useAccountSession().accountSession?.username ?? null
  return useCallback(
    (
      createdInvoice: PublicInvoice,
      { amountText, noteText, receiverAddress }: { amountText: string; noteText: string; receiverAddress: string },
    ) => {
      const invoicePagePath = buildInvoicePagePath(createdInvoice.id)
      const createdInvoiceShare: CreatedInvoiceShare = {
        linkUrl: createdInvoice.url || `${location.origin}${invoicePagePath}`,
        amountText,
        noteText,
        receiverAddress,
        acceptedSymbols: listOfferedSymbols(createdInvoice),
        madeByUsername,
        madeOnPath,
        shareOverlayWasClosed: false,
      }
      return navigate(invoicePagePath, { state: buildCreatedInvoiceHistoryState(createdInvoiceShare) })
    },
    [navigate, madeByUsername, madeOnPath],
  )
}
