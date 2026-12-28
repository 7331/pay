// The payer's wallet actions, kept on the page (not a screen) so their messages survive the screen changing under them.
// After a send, paying again stays locked until the invoice shows progress, so a second tap cannot pay twice; "Send
// again" comes only after `sentPaymentLockMilliseconds` with nothing seen. A reload restores the lock from
// sessionStorage and asks the payment check what the chain shows of that send: a failed or misdirected one unlocks.
import { useEffect, useRef, useState } from "react"

import { publicInvoiceApiPath } from "@/hooks/use_invoice_polling"
import { fetchApiJson, findApiError } from "@/lib/api_client"
import type { PaymentCheckOutcome, PaymentCheckResponse, PublicInvoice, RefundOfferList } from "@/lib/api_types"
import { describeWalletError, requestWalletAccount, sendInvoicePaymentFromWallet, signTextWithWallet } from "@/lib/browser_wallet"
import { readPayerStrings } from "@/lib/payer_language"
import { forgetSentWalletPayment, readSentWalletPayment, rememberSentWalletPayment, type SentWalletPayment } from "@/lib/payer_session_storage"
import { invoiceHasCoin } from "@/lib/payment_options"
import { readServerTimeMilliseconds } from "@/lib/server_clock"
import { invoiceIsOnMonero } from "@/pages/invoice_payment/invoice_view_rules"

export const sentPaymentLockMilliseconds = 120_000

// A restored send's check that gets no answer (offline; the API's 10-a-minute budget for public writes, which a
// payer tapping "I've paid" a few times spends) is asked again after Retry-After, else this long, this many times.
const storedSendCheckAttempts = 4
const storedSendCheckRetrySeconds = 15

// What the chain shows of a restored send that means the money is on its way to this deposit: the lock holds until
// the invoice moves, past the 2 minutes too (sending again would pay twice for sure).
const outcomesWithThePaymentOnItsWay = new Set<PaymentCheckOutcome>(["payment_counted", "payment_confirming"])

// The restored send's one line once the chain answered.
function describeRestoredSendOutcome(outcome: PaymentCheckOutcome, chainName: string): ActionMessage {
  const payerStrings = readPayerStrings()
  switch (outcome) {
    case "payment_counted":
    case "payment_confirming":
      return { tone: "info", text: payerStrings.restoredSendOnItsWay(chainName) }
    case "transaction_not_mined":
      return { tone: "info", text: payerStrings.restoredSendNotMined(chainName) }
    case "transaction_failed":
      return { tone: "error", text: payerStrings.restoredSendFailed(chainName) }
    case "other_address":
      return { tone: "error", text: payerStrings.restoredSendOtherAddress }
    case "transaction_unknown":
      return { tone: "error", text: payerStrings.restoredSendUnknown(chainName) }
    default:
      return { tone: "error", text: payerStrings.restoredSendDidNotPay }
  }
}

// Changes whenever the chain shows the invoice anything new.
function describeInvoiceProgressKey(invoice: PublicInvoice): string {
  return [invoice.status, invoice.amount_received, invoice.payments.length, invoice.amount_remaining].join("|")
}

export interface InvoicePageActions {
  walletIsBusy: boolean
  walletMessage: ActionMessage | null
  sentTransactionHash: string | null
  // When the wallet's last payment was handed over, while the invoice has shown nothing new since; else null.
  sentPaymentAwaitingChainSinceMilliseconds: number | null
  // The payment check found that send on its way to this deposit: no "Send again" while the invoice catches up.
  sentPaymentIsSeenOnChain: boolean
  payWithBrowserWallet(): Promise<void>
  refundRequest: RefundRequest
}

export function useInvoicePageActions(invoice: PublicInvoice | null, applyInvoice: (nextInvoice: PublicInvoice) => void): InvoicePageActions {
  const [walletIsBusy, setWalletIsBusy] = useState(false)
  const walletRequestIsOpen = useRef(false)
  const [walletMessage, setWalletMessage] = useState<ActionMessage | null>(null)
  // undefined until this page load sends or hears back about the stored send; meanwhile the stored one stands, so the
  // first frame after a reload is already locked.
  const [decidedSentWalletPayment, setSentWalletPayment] = useState<SentWalletPayment | null | undefined>(undefined)
  // Null without a coin and on Monero, which has no injected wallet: nothing here touches a wallet then.
  const walletInvoice = invoice && invoiceHasCoin(invoice) && !invoiceIsOnMonero(invoice) ? invoice : null
  const storedSentWalletPayment = decidedSentWalletPayment === undefined && walletInvoice ? readSentWalletPayment(walletInvoice.id) : null
  const sentWalletPayment = decidedSentWalletPayment === undefined ? storedSentWalletPayment : decidedSentWalletPayment
  const [sentPaymentIsSeenOnChain, setSentPaymentIsSeenOnChain] = useState(false)
  // The invoice whose stored send was already checked on the chain: once per page load, not on every poll.
  const sentPaymentCheckedForInvoiceId = useRef<string | null>(null)
  // A late answer about a stored send must never roll back a newer payment or an invoice that moved on.
  const storedSendIsObsolete = useRef(false)
  const storedSendCheckRetryTimer = useRef<number | undefined>(undefined)
  const refundRequest = useRefundRequest(invoice, applyInvoice)
  const payerStrings = readPayerStrings()

  async function payWithBrowserWallet() {
    // The ref, not the state, so two taps inside one frame cannot both reach the wallet.
    if (!walletInvoice || walletRequestIsOpen.current) return
    walletRequestIsOpen.current = true
    const invoiceProgressKeyWhenSent = describeInvoiceProgressKey(walletInvoice)
    setWalletIsBusy(true)
    // An earlier send the invoice shows is done with. One it doesn't show yet stays until the wallet sends again: a
    // declined "Send again" must leave its lock and warning as they were.
    if (sentPaymentAwaitingChainSinceMilliseconds === null) setSentWalletPayment(null)
    setWalletMessage({ tone: "info", text: payerStrings.confirmPaymentInWallet })
    try {
      const transactionHash = await sendInvoicePaymentFromWallet(walletInvoice)
      const nextSentWalletPayment = { transactionHash, sentAtMilliseconds: readServerTimeMilliseconds(), invoiceProgressKeyWhenSent }
      storedSendIsObsolete.current = true
      rememberSentWalletPayment(walletInvoice.id, nextSentWalletPayment)
      setSentWalletPayment(nextSentWalletPayment)
      setSentPaymentIsSeenOnChain(false)
      setWalletMessage({ tone: "success", text: payerStrings.sentPageUpdatesItself })
    } catch (walletError) {
      setWalletMessage({ tone: "error", text: describeWalletError(walletError) })
    } finally {
      walletRequestIsOpen.current = false
      setWalletIsBusy(false)
    }
  }

  const sentPaymentAwaitingChainSinceMilliseconds =
    sentWalletPayment && walletInvoice && describeInvoiceProgressKey(walletInvoice) === sentWalletPayment.invoiceProgressKeyWhenSent
      ? sentWalletPayment.sentAtMilliseconds
      : null
  // A reload before the invoice moved: the stored send already locks the page; the chain says what became of it.
  const storedSendIsUndecided = decidedSentWalletPayment === undefined && sentPaymentAwaitingChainSinceMilliseconds !== null
  const storedSendAwaitsCheck = storedSendIsUndecided && storedSentWalletPayment?.transactionHash != null
  useEffect(() => {
    if (!walletInvoice || !storedSendAwaitsCheck || sentPaymentCheckedForInvoiceId.current === walletInvoice.id) return
    const checkedInvoiceId = walletInvoice.id
    const chainName = walletInvoice.chain.name
    const storedSend = readSentWalletPayment(checkedInvoiceId)
    if (!storedSend) return
    const { transactionHash, sentAtMilliseconds } = storedSend
    sentPaymentCheckedForInvoiceId.current = checkedInvoiceId
    function checkStoredSend(attemptNumber: number) {
      if (storedSendIsObsolete.current) return
      fetchApiJson<PaymentCheckResponse>(publicInvoiceApiPath(checkedInvoiceId, "/payment-checks"), {
        method: "POST",
        body: { transaction_hash: transactionHash },
      })
        .then((paymentCheck) => {
          if (storedSendIsObsolete.current) return
          // A send the RPCs don't know yet, within the lock's 2 minutes, is most likely still on its way to them: a
          // reload seconds after sending must not unlock a second payment. It reads as not mined.
          const sendIsTooRecentToCallUnknown =
            paymentCheck.outcome === "transaction_unknown" &&
            readServerTimeMilliseconds() - sentAtMilliseconds < sentPaymentLockMilliseconds
          const outcomeToShow = sendIsTooRecentToCallUnknown ? "transaction_not_mined" : paymentCheck.outcome
          if (outcomesWithThePaymentOnItsWay.has(outcomeToShow)) {
            setSentPaymentIsSeenOnChain(true)
            setSentWalletPayment(storedSend)
          } else if (outcomeToShow === "transaction_not_mined") {
            setSentWalletPayment(storedSend)
          } else {
            // That send can't pay this invoice: unlock, so the payer can pay again after reading why.
            forgetSentWalletPayment(checkedInvoiceId)
            setSentWalletPayment(null)
          }
          setWalletMessage(describeRestoredSendOutcome(outcomeToShow, chainName))
          applyInvoice(paymentCheck.invoice)
        })
        .catch((checkError) => {
          if (storedSendIsObsolete.current) return
          // No answer (offline, rate limited): the lock and "Checking…" stand while it asks again after the answer's
          // Retry-After; after the last try, the lock and its 2-minute way out stand, as right after a send.
          if (attemptNumber < storedSendCheckAttempts && readSentWalletPayment(checkedInvoiceId)) {
            const retryAfterSeconds = findApiError(checkError)?.retryAfterSeconds
            const waitSeconds = Math.min(retryAfterSeconds ?? storedSendCheckRetrySeconds, 60)
            storedSendCheckRetryTimer.current = window.setTimeout(() => checkStoredSend(attemptNumber + 1), waitSeconds * 1000)
            return
          }
          setSentWalletPayment(storedSend)
          setWalletMessage({ tone: "success", text: readPayerStrings().sentPageUpdatesItself })
        })
    }
    checkStoredSend(1)
  }, [walletInvoice, storedSendAwaitsCheck, applyInvoice])
  useEffect(() => () => window.clearTimeout(storedSendCheckRetryTimer.current), [])

  // The invoice moved since the send: the stored send has done its job.
  const sentPaymentShowedProgress = sentWalletPayment !== null && walletInvoice !== null && sentPaymentAwaitingChainSinceMilliseconds === null
  useEffect(() => {
    if (!sentPaymentShowedProgress || !walletInvoice) return
    storedSendIsObsolete.current = true
    forgetSentWalletPayment(walletInvoice.id)
  }, [sentPaymentShowedProgress, walletInvoice])

  // While the stored send stands undecided: being checked, or, sent without a hash, only waiting for the invoice.
  let storedSendMessage: ActionMessage | null = null
  if (storedSendAwaitsCheck && walletInvoice) storedSendMessage = { tone: "info", text: payerStrings.checkingLastPayment(walletInvoice.chain.name) }
  else if (storedSendIsUndecided) storedSendMessage = { tone: "success", text: payerStrings.sentPageUpdatesItself }

  return {
    walletIsBusy,
    walletMessage: walletMessage ?? storedSendMessage,
    sentTransactionHash: sentWalletPayment?.transactionHash ?? null,
    sentPaymentAwaitingChainSinceMilliseconds,
    sentPaymentIsSeenOnChain: sentPaymentAwaitingChainSinceMilliseconds !== null && sentPaymentIsSeenOnChain,
    payWithBrowserWallet,
    refundRequest,
  }
}

// Asking for money back from the page: the wallet that sent it connects, the server gives each sender a message to sign
// (`POST refund-offers`), the wallet signs it with personal_sign, and `POST refund-requests` takes the signature. Only
// the paying address can sign for its money; nothing moves by the signature itself.
interface ActionMessage {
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
function useRefundRequest(invoice: PublicInvoice | null, applyInvoice: (nextInvoice: PublicInvoice) => void): RefundRequest {
  const [isBusy, setIsBusy] = useState(false)
  const [message, setMessage] = useState<ActionMessage | null>(null)

  async function requestRefund() {
    if (!invoice) return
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
