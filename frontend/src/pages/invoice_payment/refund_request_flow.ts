// Asking for money back from the page: the wallet that sent it connects, the server gives each sender a message to sign
// (`POST refund-offers`), the wallet signs it with personal_sign, and `POST refund-requests` takes the signature. Only
// the paying address can sign for its money; nothing moves by the signature itself.
import { useState } from "react"

import { publicInvoiceApiPath } from "@/hooks/use_invoice_polling"
import { fetchApiJson } from "@/lib/api_client"
import type { PublicInvoice, RefundOfferList } from "@/lib/api_types"
import { describeWalletError, requestWalletAccount, signTextWithWallet } from "@/lib/browser_wallet"
import { readPayerStrings } from "@/lib/payer_language"
import { invoiceIsOnMonero } from "@/pages/invoice_payment/invoice_view_rules"

export interface ActionMessage {
  tone: "info" | "success" | "error"
  text: string
}

export interface RefundRequest {
  isBusy: boolean
  message: ActionMessage | null
  showMessage(message: ActionMessage): void
  requestRefund(): Promise<void>
}

// On the page, not a screen, so the message and the open request survive the screen changing under them.
export function useRefundRequest(invoice: PublicInvoice | null, applyInvoice: (nextInvoice: PublicInvoice) => void): RefundRequest {
  const [isBusy, setIsBusy] = useState(false)
  const [message, setMessage] = useState<ActionMessage | null>(null)

  async function requestRefund() {
    if (!invoice || invoiceIsOnMonero(invoice)) return
    const payerStrings = readPayerStrings()
    setIsBusy(true)
    try {
      setMessage({ tone: "info", text: payerStrings.connectWalletThatSent })
      const connectedAccount = await requestWalletAccount()
      const { items: offers } = await fetchApiJson<RefundOfferList>(publicInvoiceApiPath(invoice.id, "/refund-offers"), { method: "POST" })
      const matchingOffer = offers.find((offer) => offer.to_address.toLowerCase() === connectedAccount.toLowerCase())
      if (!matchingOffer) {
        const payingAddresses = offers.map((offer) => offer.to_address).join(", ")
        setMessage({ tone: "error", text: payerStrings.walletDidNotPayInvoice(connectedAccount, payingAddresses) })
        return
      }
      setMessage({ tone: "info", text: payerStrings.signRefundRequest })
      const signature = await signTextWithWallet(matchingOffer.message, connectedAccount)
      const updatedInvoice = await fetchApiJson<PublicInvoice>(publicInvoiceApiPath(invoice.id, "/refund-requests"), {
        method: "POST",
        body: { nonce: matchingOffer.nonce, signature },
      })
      // The refund screen that follows says where the money goes; a message on top would repeat it.
      setMessage(null)
      applyInvoice(updatedInvoice)
    } catch (refundError) {
      setMessage({ tone: "error", text: describeWalletError(refundError) })
    } finally {
      setIsBusy(false)
    }
  }

  return { isBusy, message, showMessage: setMessage, requestRefund }
}
