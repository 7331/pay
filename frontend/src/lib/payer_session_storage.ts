// What a payer's tab remembers about an invoice, and nothing past the tab.
//
// The browser wallet's last send for an invoice, kept in sessionStorage so a reload before the watcher saw the payment
// keeps the send lock; a new tab starts without it
// (https://developer.mozilla.org/en-US/docs/Web/API/Window/sessionStorage). A browser without storage keeps the lock
// for the page's life only.
import * as z from "zod/mini"

import type { PublicInvoice } from "@/lib/api_types"

const sentWalletPaymentKeyPrefix = "pay_7331_sent_wallet_payment:"

const sentWalletPaymentSchema = z.object({
  // Null when the wallet answered no hash: the lock then holds with nothing to ask the chain.
  transactionHash: z.nullable(z.string()),
  sentAtMilliseconds: z.number(),
  // The invoice as it stood when the wallet sent (`describeInvoiceProgressKey`); a different key means it moved.
  invoiceProgressKeyWhenSent: z.string(),
})

export type SentWalletPayment = z.infer<typeof sentWalletPaymentSchema>

function buildSentWalletPaymentKey(invoiceId: string): string {
  return `${sentWalletPaymentKeyPrefix}${invoiceId}`
}

export function readSentWalletPayment(invoiceId: string): SentWalletPayment | null {
  try {
    const storedText = window.sessionStorage.getItem(buildSentWalletPaymentKey(invoiceId))
    if (!storedText) return null
    return sentWalletPaymentSchema.safeParse(JSON.parse(storedText)).data ?? null
  } catch {
    return null
  }
}

export function rememberSentWalletPayment(invoiceId: string, sentWalletPayment: SentWalletPayment): void {
  try {
    window.sessionStorage.setItem(buildSentWalletPaymentKey(invoiceId), JSON.stringify(sentWalletPayment))
  } catch {
    // No storage: the lock still holds for this page's life (the caller keeps it in state).
  }
}

export function forgetSentWalletPayment(invoiceId: string): void {
  try {
    window.sessionStorage.removeItem(buildSentWalletPaymentKey(invoiceId))
  } catch {
    // Nothing was stored.
  }
}

// The payer's one tap on "Pay 5.00 USDC on Polygon" before the address shows, remembered per
// invoice, chain and coin in sessionStorage so a reload or a poll doesn't ask again; a new tab asks once more. `/l/`
// writes it for the invoice its tap made, so that payer lands on the send screen. A browser without storage (some
// private modes) just asks again after a reload.
const coinNetworkConfirmationKeyPrefix = "pay_7331_coin_network_confirmed:"

// Null until a coin is picked: there is nothing to confirm yet.
export function buildCoinNetworkConfirmationKey({ id, chain, asset }: PublicInvoice): string | null {
  return chain && asset ? `${coinNetworkConfirmationKeyPrefix}${id}:${chain.id}:${asset.symbol}` : null
}

export function readCoinNetworkConfirmation(confirmationKey: string): boolean {
  try {
    return window.sessionStorage.getItem(confirmationKey) === "confirmed"
  } catch {
    return false
  }
}

export function rememberCoinNetworkConfirmation(confirmationKey: string): void {
  try {
    window.sessionStorage.setItem(confirmationKey, "confirmed")
  } catch {
    // No storage: the confirmation still holds for this page's life (the caller keeps it in state).
  }
}
