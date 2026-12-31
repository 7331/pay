// What an invoice's status and its refunds mean, shared by the payer page and the account's activity. No words here, so
// the account pages that import it never carry the payer's language strings (main.tsx).
import type { InvoiceStatus, PublicInvoice } from "@/lib/api_types"

type InvoiceRefund = PublicInvoice["refunds"][number]

export function statusIsPaid(invoiceStatus: InvoiceStatus): boolean {
  return invoiceStatus === "paid" || invoiceStatus === "overpaid"
}

export function statusIsUnpaid(invoiceStatus: InvoiceStatus): boolean {
  return invoiceStatus === "awaiting_asset" || invoiceStatus === "awaiting_payment"
}

// Still open, but its network is switched off here: a payment would go unnoticed, so nothing is asked for.
export function invoiceWaitsForItsNetwork(invoice: PublicInvoice): boolean {
  if (!invoice.is_network_off || invoice.closed_at !== null) return false
  return statusIsUnpaid(invoice.status) || invoice.status === "confirming" || invoice.status === "underpaid"
}

// It ended without arriving, or without proof that it did: nothing moves until the operator or the seller acts.
export function refundIsStuck(refund: InvoiceRefund): boolean {
  return refund.status === "failed" || refund.status === "needs_owner"
}

// The invoice's own refunds: those in its asset. A stray coin sent back is not the invoice's money going back, so it
// never makes the invoice "Refunded" or "Refund on its way".
export function listInvoiceAssetRefunds(invoice: PublicInvoice): InvoiceRefund[] {
  return invoice.refunds.filter((refund) => !invoice.asset || !refund.asset_symbol || refund.asset_symbol === invoice.asset.symbol)
}

// An underpaid invoice whose money is going back (the payer's signed request, or the account's refund) stays
// `underpaid` until the watcher closes it, but nothing more should go into it: no price refresh, no "send the rest". A
// failed refund does not count; its offer comes back and the payer may ask again.
export function listRefundsUnderway(invoice: PublicInvoice): InvoiceRefund[] {
  if (invoice.status !== "underpaid") return []
  return listInvoiceAssetRefunds(invoice).filter((refund) => refund.status !== "failed")
}

// A cancelled invoice whose own money went back reads "Refunded" rather than "Cancelled".
export function invoiceWasRefunded(invoice: PublicInvoice): boolean {
  return invoice.status === "cancelled" && listInvoiceAssetRefunds(invoice).length > 0
}
