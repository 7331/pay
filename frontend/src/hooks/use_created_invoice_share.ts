// What the creating tab carries from `/` to the invoice or quantity link it just made: "Create link" navigates to its
// page with this in the history entry's state (react-router keeps it in `history.state`), so the address bar is the
// link, a reload of that entry keeps the creator's share overlay and icon, and anyone else opening the link gets the
// plain payer page. Nothing goes to localStorage or sessionStorage. The browser keeps an entry's state across a site
// update, so state in another shape reads as none: the maker then sees the plain page.
import { useLocation, useNavigate } from "react-router"
import * as z from "zod/mini"

import { useAccountSession } from "@/hooks/use_account_session"
import type { AccountPaymentLink, PublicInvoice } from "@/lib/api_types"
import { formatPrice } from "@/lib/invoice_price"
import { listOfferedSymbols, listSymbolsOfPaymentOptions } from "@/lib/payment_options"

const createdInvoiceShareSchema = z.object({
  linkUrl: z.string(),
  amountText: z.string(),
  noteText: z.string(),
  // Where the money goes and the coins the payer may use, shown on the overlay so a wrong paste is caught before
  // sharing; "Make another" carries the receiver back to the form.
  receiverAddress: z.string(),
  acceptedSymbols: z.array(z.string()),
  // The account that made it, null signed out: only that account's form takes the receiver over.
  madeByUsername: z.nullable(z.string()),
  // The form it came from (`/`), where "Make another" goes.
  madeOnPath: z.string(),
  // Set once the creator closes the overlay, so a reload shows the payer view with the share icon, not the overlay.
  shareOverlayWasClosed: z.boolean(),
})

export type CreatedInvoiceShare = z.infer<typeof createdInvoiceShareSchema>

const createdShareStateSchema = z.object({ createdInvoiceShare: createdInvoiceShareSchema })

export function readCreatedInvoiceShare(historyState: unknown): CreatedInvoiceShare | null {
  return createdShareStateSchema.safeParse(historyState).data?.createdInvoiceShare ?? null
}

export function buildInvoicePagePath(invoiceId: string): string {
  return `/i/${encodeURIComponent(invoiceId)}`
}

// Goes to the page of the invoice or quantity link just made, under the share overlay. Pushes (not replaces) its entry,
// so Back returns to the form, fresh.
export function useNavigateToCreatedLink() {
  const navigate = useNavigate()
  const { pathname: madeOnPath } = useLocation()
  const madeByUsername = useAccountSession().accountSession?.username ?? null
  return (created: PublicInvoice | AccountPaymentLink, receiverAddress: string) => {
    const isQuantityLink = "quantity" in created
    const createdInvoiceShare: CreatedInvoiceShare = {
      linkUrl: created.url,
      amountText: isQuantityLink ? `${formatPrice(created.price)} × ${created.quantity}` : formatPrice(created.price),
      noteText: created.note,
      receiverAddress,
      acceptedSymbols: isQuantityLink ? listSymbolsOfPaymentOptions(created.payment_options) : listOfferedSymbols(created),
      madeByUsername,
      madeOnPath,
      shareOverlayWasClosed: false,
    }
    return navigate(isQuantityLink ? `/l/${encodeURIComponent(created.id)}` : buildInvoicePagePath(created.id), { state: { createdInvoiceShare } })
  }
}

// "Make another" goes back to the form with the receiver and who made it in that entry's state, so the next link pays
// the same address; a plain visit or Back gets a fresh form.
const makeAnotherStateSchema = z.object({
  receiverAddressForNextInvoice: z.string().check(z.minLength(1)),
  madeByUsername: z.nullable(z.string()),
})

// Null for another account's form: its links must not pay the previous account's receiver.
export function readReceiverAddressForNextInvoice(historyState: unknown, username: string | null): string | null {
  const { data: makeAnotherState } = makeAnotherStateSchema.safeParse(historyState)
  if (!makeAnotherState) return null
  const { receiverAddressForNextInvoice, madeByUsername } = makeAnotherState
  return madeByUsername === null || madeByUsername === username ? receiverAddressForNextInvoice : null
}

// A payer whose tap on a quantity link's coin made an invoice gets that invoice's id written into the `/l/` entry before
// going on to `/i/{id}`: Back then offers that invoice again instead of the picker, which would take a second slot.
const takenInvoiceStateSchema = z.object({ paymentLinkTakenInvoiceId: z.string().check(z.minLength(1)) })

export function readPaymentLinkTakenInvoiceId(historyState: unknown): string | null {
  return takenInvoiceStateSchema.safeParse(historyState).data?.paymentLinkTakenInvoiceId ?? null
}
