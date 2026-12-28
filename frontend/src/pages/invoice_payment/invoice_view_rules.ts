// Which screen an invoice shows, and the words for its states.
import {
  buildExplorerTransactionUrl,
  convertBaseUnitsToDecimal,
  convertDecimalToBaseUnits,
  countDecimalPlaces,
  formatAmountToSendForDisplay,
  formatDecimalForDisplay,
  formatFiatAmount,
  formatInvoiceCoinAmount,
  shortenMiddle,
  sumDecimals,
} from "@/lib/amount_formatting"
import type { OperationStatus, PublicInvoice } from "@/lib/api_types"
import { formatPrice, invoiceIsPricedInMoney } from "@/lib/invoice_price"
import { readPayerLanguageTag, readPayerStrings } from "@/lib/payer_language"
import type { StrayPaymentOutcome } from "@/lib/payer_strings/payer_strings_type"
import { invoiceHasCoin } from "@/lib/payment_options"
import { deadlineHasPassed, formatLocalDateTime } from "@/lib/time_formatting"
import {
  invoiceWasRefunded,
  listInvoiceAssetRefunds,
  listRefundsUnderway,
  refundIsStuck,
  statusIsPaid,
  statusIsUnpaid,
} from "@/pages/invoice_payment/invoice_rules"

type InvoiceViewKind = "choose_coin" | "send_payment" | "price_lapsed" | "refund_underway" | "confirming" | "paid" | "closed"

function quoteHasLapsed(invoice: PublicInvoice): boolean {
  return invoiceIsPricedInMoney(invoice) && invoice.quote !== null && deadlineHasPassed(invoice.quote.expires_at)
}

// An underpaid invoice takes no more money once the server closed it (a refund does that too, also when it then fails) or
// its top-up time is over. It stays `underpaid` all the same.
function underpaidInvoiceTakesNoMore(invoice: PublicInvoice): boolean {
  if (invoice.status !== "underpaid") return false
  return invoice.closed_at !== null || deadlineHasPassed(invoice.underpaid_open_until)
}

function invoiceIsPayable(invoice: PublicInvoice): boolean {
  if (!invoiceHasCoin(invoice)) return false
  if (invoice.status === "awaiting_payment") return invoice.expires_at !== null && !deadlineHasPassed(invoice.expires_at)
  if (invoice.status === "underpaid") return !underpaidInvoiceTakesNoMore(invoice) && !quoteHasLapsed(invoice)
  return false
}

// The watcher marks it `expired` on its next tick; until then the API still says `awaiting_asset`, and picking a coin
// would only fail.
function invoiceExpiredBeforeCoinChosen(invoice: PublicInvoice): boolean {
  return invoice.status === "awaiting_asset" && deadlineHasPassed(invoice.expires_at)
}

// An XMR invoice: no injected wallet, no refund path, no stray money; the payer page says "Seen" and counts
// confirmations instead.
export function invoiceIsOnMonero(invoice: PublicInvoice): boolean {
  return invoice.chain?.kind === "monero"
}

// Monero's block target is 120 s (`DIFFICULTY_TARGET_V2` in
// https://github.com/monero-project/monero/blob/release-v0.18/src/cryptonote_config.h).
const moneroBlockTargetMinutes = 2

// Money on its way to an open invoice, a top-up of an underpaid one too (its status stays `underpaid` meanwhile). The page
// shows the confirming screen for it rather than the send screen, so the payer does not send twice while it confirms.
function paymentIsOnItsWay(invoice: PublicInvoice): boolean {
  return invoice.is_payment_seen && (invoice.status === "awaiting_payment" || invoice.status === "underpaid")
}

interface MoneroConfirmationProgress {
  // "Seen" (pool only) or "Confirming 3 of 10".
  title: string
  // The ring's arc: a sliver while only seen, then confirmations over the final count, never full (the paid screen's
  // check is the finish).
  arcFraction: number
  // Null while only seen: the pool row's amount is not on the wire.
  blocksLeft: number | null
}

export function describeMoneroConfirmationProgress(invoice: PublicInvoice): MoneroConfirmationProgress {
  const { confirmations, required_confirmations: requiredConfirmations } = invoice
  const payerStrings = readPayerStrings()
  const onlySeen = { title: payerStrings.statusSeenOnMonero, arcFraction: 0.06, blocksLeft: null }
  if (invoice.payments.length === 0 || confirmations === null || requiredConfirmations === null) return onlySeen
  // `confirmations` reads 0 before a payment is credited too.
  if (invoice.status !== "confirming" && confirmations >= requiredConfirmations) return onlySeen
  const shownConfirmations = Math.min(confirmations, requiredConfirmations)
  return {
    title: payerStrings.statusConfirmingCount(shownConfirmations, requiredConfirmations),
    arcFraction: Math.min(Math.max(shownConfirmations / requiredConfirmations, 0.06), 0.94),
    blocksLeft: requiredConfirmations - shownConfirmations,
  }
}

// The confirming screen's one line on Monero: what is on its way and roughly how long until it counts.
export function describeMoneroConfirmingLine(blocksLeft: number | null, amountSeenText: string | null): string {
  const payerStrings = readPayerStrings()
  if (blocksLeft === null || amountSeenText === null) return payerStrings.moneroInPool(moneroBlockTargetMinutes)
  if (blocksLeft === 0) return payerStrings.moneroFinalAnyMoment(amountSeenText)
  return payerStrings.moneroFinalInMinutes(amountSeenText, blocksLeft * moneroBlockTargetMinutes)
}

export function classifyInvoiceView(invoice: PublicInvoice): InvoiceViewKind {
  if (invoice.status === "awaiting_asset") return invoiceExpiredBeforeCoinChosen(invoice) ? "closed" : "choose_coin"
  if (listRefundsUnderway(invoice).length > 0) return "refund_underway"
  if (listInvoiceAssetRefunds(invoice).length === 0 && paymentIsOnItsWay(invoice)) return "confirming"
  if (invoiceIsPayable(invoice)) return "send_payment"
  if (underpaidInvoiceTakesNoMore(invoice)) return "closed"
  if (invoice.status === "underpaid" && quoteHasLapsed(invoice)) return "price_lapsed"
  if (invoice.status === "confirming") return "confirming"
  if (statusIsPaid(invoice.status)) return "paid"
  return "closed"
}

export function describeInvoiceStatusTitle(invoice: PublicInvoice): string {
  const payerStrings = readPayerStrings()
  if (classifyInvoiceView(invoice) === "confirming") {
    return invoiceIsOnMonero(invoice) ? describeMoneroConfirmationProgress(invoice).title : payerStrings.statusConfirming
  }
  switch (invoice.status) {
    case "awaiting_asset":
      return invoiceExpiredBeforeCoinChosen(invoice) ? payerStrings.statusExpired : payerStrings.statusChooseHowToPay
    case "awaiting_payment":
      return deadlineHasPassed(invoice.expires_at) ? payerStrings.statusTimesUp : payerStrings.statusAwaitingPayment
    case "underpaid":
      // A refund that ended unproven (`needs_owner`) or failed moves nothing, so the heading says it is held up.
      if (listInvoiceAssetRefunds(invoice).length > 0) return refundIsHeldUp(invoice) ? payerStrings.statusRefundHeldUp : payerStrings.statusRefundOnItsWay
      if (underpaidInvoiceTakesNoMore(invoice)) return payerStrings.statusTimesUp
      return quoteHasLapsed(invoice) ? payerStrings.statusPriceExpired : payerStrings.statusUnderpaid
    case "paid":
    case "overpaid":
      // The extra gets its own sentence on the paid screen; the heading stays one word.
      return payerStrings.statusPaid
    case "expired":
      return payerStrings.statusExpired
    case "cancelled":
      return invoiceWasRefunded(invoice) ? payerStrings.statusRefunded : payerStrings.statusCancelled
    default:
      // A status newer than this tab.
      return invoice.status
  }
}

// One sentence a payer reads, and the refund on the explorer when the sentence ends on where it went.
export interface OutcomeSentence {
  text: string
  refundTransactionUrl: string | null
}

// What became of the invoice's own refunds, as one outcome: all sent, some still on the way, or one that didn't go
// through (the API leaves out a failed attempt that a later one replaced, so a failure here is one nobody retried).
interface RefundOutcome {
  state: "sent" | "underway" | "stuck"
  amountText: string
  recipientText: string
  refundTransactionUrl: string | null
}

function summarizeRefundOutcome(invoice: PublicInvoice, refunds: PublicInvoice["refunds"]): RefundOutcome | null {
  if (refunds.length === 0 || !invoice.asset) return null
  const { decimals, symbol } = invoice.asset
  const movingRefunds = refunds.filter((refund) => !refundIsStuck(refund))
  const movingBaseUnits = movingRefunds.reduce((sum, refund) => sum + convertDecimalToBaseUnits(refund.amount, decimals), 0n)
  let state: RefundOutcome["state"] = "stuck"
  if (refunds.every((refund) => refund.status === "final")) state = "sent"
  else if (movingRefunds.some((refund) => refund.status !== "final")) state = "underway"
  const recipients = [...new Set(refunds.map((refund) => refund.to_address).filter((address) => address !== null))]
  // One link can stand for one transaction only.
  const sentTransactionHash = state === "sent" && refunds.length === 1 ? refunds[0].transaction_hash : null
  return {
    state,
    amountText: `${formatDecimalForDisplay(convertBaseUnitsToDecimal(movingBaseUnits, decimals))} ${symbol}`,
    recipientText: recipients.length === 1 ? shortenMiddle(recipients[0]) : readPayerStrings().walletsThatSentIt,
    refundTransactionUrl: sentTransactionHash && invoice.chain ? buildExplorerTransactionUrl(invoice.chain.explorer_url, sentTransactionHash) : null,
  }
}

// An underpaid invoice whose refunds all stopped short of final ("held up": `needs_owner` may still have moved money,
// so the words never say it didn't go).
function refundIsHeldUp(invoice: PublicInvoice): boolean {
  return summarizeRefundOutcome(invoice, listInvoiceAssetRefunds(invoice))?.state === "stuck"
}

// "<what> went back to 0x2c78…Debd" with the refund linked after it, else the sentence with its full stop.
function describeSentRefund(sentence: string, outcome: RefundOutcome): OutcomeSentence {
  return outcome.refundTransactionUrl
    ? { text: sentence, refundTransactionUrl: outcome.refundTransactionUrl }
    : { text: `${sentence}.`, refundTransactionUrl: null }
}

function plainSentence(text: string): OutcomeSentence {
  return { text, refundTransactionUrl: null }
}

export function describeClosedInvoiceLine(invoice: PublicInvoice): OutcomeSentence {
  const payerStrings = readPayerStrings()
  if (invoice.status === "awaiting_payment") return plainSentence(payerStrings.checkingLastSecondPayment)
  if (invoice.status === "awaiting_asset" || (invoice.status === "expired" && invoice.payments.length === 0)) {
    return plainSentence(payerStrings.linkExpiredAskForNew)
  }
  const refundOutcome = invoice.status === "cancelled" ? summarizeRefundOutcome(invoice, listInvoiceAssetRefunds(invoice)) : null
  if (refundOutcome?.state === "sent") {
    return describeSentRefund(payerStrings.yourAmountWentBackTo(refundOutcome.amountText, refundOutcome.recipientText), refundOutcome)
  }
  if (refundOutcome?.state === "underway") {
    return plainSentence(payerStrings.yourAmountGoingBackTo(refundOutcome.amountText, refundOutcome.recipientText))
  }
  if (refundOutcome?.state === "stuck") return plainSentence(payerStrings.refundHeldUpSellerFollowsUp)
  if (invoice.status === "cancelled") return plainSentence(payerStrings.receiverCancelledInvoice)
  if (invoice.status === "underpaid") {
    if (refundIsHeldUp(invoice)) return plainSentence(payerStrings.refundHeldUpDontSendMore)
    const receivedText = formatInvoiceCoinAmount(invoice, invoice.amount_received)
    if (receivedText) return plainSentence(payerStrings.topUpsAreOver(receivedText))
  }
  return plainSentence(payerStrings.invoiceClosed)
}

// Where the money of a refund underway goes: "Your 20.00 POL is on its way back to 0x2c78…Debd." ("went back" once
// every refund is final, until the watcher closes the invoice as Refunded).
export function describeRefundUnderwayLine(invoice: PublicInvoice): OutcomeSentence {
  const payerStrings = readPayerStrings()
  const refundOutcome = summarizeRefundOutcome(invoice, listRefundsUnderway(invoice))
  if (!refundOutcome) return plainSentence(payerStrings.moneyOnItsWayBack)
  if (refundOutcome.state === "sent") {
    return describeSentRefund(payerStrings.yourAmountWentBackTo(refundOutcome.amountText, refundOutcome.recipientText), refundOutcome)
  }
  // A refund that ended `needs_owner` keeps the invoice open with nothing moving, so no amount "on its way".
  if (refundOutcome.state === "stuck") return plainSentence(payerStrings.refundHeldUpDontSendMore)
  return plainSentence(payerStrings.yourAmountGoingBackDontSendMore(refundOutcome.amountText, refundOutcome.recipientText))
}

// What became of an overpay's extra, in one sentence: "10.50 POL extra went back to 0x6d60…dfb2" (linked), going back
// by itself, or who settles it. Empty unless the invoice is overpaid.
export function describeExtraOutcome(invoice: PublicInvoice): OutcomeSentence | null {
  if (invoice.status !== "overpaid") return null
  const payerStrings = readPayerStrings()
  const refundOutcome = summarizeRefundOutcome(invoice, listInvoiceAssetRefunds(invoice))
  if (refundOutcome?.state === "sent") {
    return describeSentRefund(payerStrings.extraWentBackTo(refundOutcome.amountText, refundOutcome.recipientText), refundOutcome)
  }
  if (refundOutcome?.state === "underway") {
    return plainSentence(payerStrings.extraGoingBackByItself(refundOutcome.amountText, refundOutcome.recipientText))
  }
  if (refundOutcome?.state === "stuck") return plainSentence(payerStrings.extraHeldUp)
  switch (invoice.refund_offer.unavailable_reason) {
    case "receiver_settles":
    case "unknown_sender":
    case "contract_sender":
      return plainSentence(payerStrings.askSellerForExtra)
    case "refund_in_progress":
      return plainSentence(payerStrings.extraGoesBackByItself)
    case "already_refunded":
      return plainSentence(payerStrings.extraWentBack)
    case "below_minimum":
      return plainSentence(payerStrings.extraTooSmall)
    case "price_unavailable":
      // The watcher sends an overpay's extra back by itself once prices can be read.
      return plainSentence(payerStrings.extraBackOncePricesReadable)
    default:
      return null
  }
}

type StrayPayment = PublicInvoice["stray_payments"][number]

// What became of one stray payment: only an `automatic` one goes back by itself, by the refund to whoever sent it. When
// every such refund failed or ended `needs_owner`, the seller has the money.
function readStrayPaymentOutcome(invoice: PublicInvoice, strayPayment: StrayPayment): StrayPaymentOutcome {
  if (strayPayment.refund_handling !== "automatic") return "goes_to_seller"
  const senderAddress = strayPayment.from_address?.toLowerCase()
  const refundsToSender = invoice.refunds.filter(
    (refund) => refund.asset_symbol === strayPayment.asset_symbol && refund.to_address?.toLowerCase() === senderAddress,
  )
  if (refundsToSender.length === 0) return "being_sent_back"
  if (refundsToSender.every(refundIsStuck)) return "goes_to_seller"
  return refundsToSender.every((refund) => refund.status === "final") ? "was_sent_back" : "being_sent_back"
}

// The words for money in a coin the invoice did not ask for: what came, and that it is going or went back to where it
// came from, or that the seller has it; one sentence per outcome. Empty without any.
export function describeStrayPaymentLine(invoice: PublicInvoice): string {
  const outcomes = new Set(invoice.stray_payments.map((strayPayment) => readStrayPaymentOutcome(invoice, strayPayment)))
  return [...outcomes]
    .map((outcome) => {
      const strayPayments = invoice.stray_payments.filter((strayPayment) => readStrayPaymentOutcome(invoice, strayPayment) === outcome)
      return readPayerStrings().strayPaymentLine(formatPayerList(describeStrayAmounts(strayPayments)), invoice.asset?.symbol ?? null, outcome)
    })
    .join(" ")
}

// Stray money summed per coin, in the order the coins first arrived: ["1.00 USDC", "2.00 POL"].
function describeStrayAmounts(strayPayments: StrayPayment[]): string[] {
  return [...new Set(strayPayments.map((strayPayment) => strayPayment.asset_symbol))].map((assetSymbol) => {
    const amounts = strayPayments.filter((strayPayment) => strayPayment.asset_symbol === assetSymbol).map((strayPayment) => strayPayment.amount)
    return `${formatDecimalForDisplay(sumDecimals(amounts))} ${assetSymbol}`
  })
}

// One line about getting an underpayment back, or nothing.
export function describeUnderpaidRefundLine(invoice: PublicInvoice): string {
  const refundOffer = invoice.refund_offer
  if (refundOffer.is_available || invoice.status !== "underpaid") return ""
  if (refundOffer.unavailable_reason === "payment_window_open" && invoice.expires_at) {
    return readPayerStrings().underpaidRefundFrom(formatPayerDateTime(invoice.expires_at))
  }
  // No price, so whether it is big enough to send back is unknown, not "too small".
  if (refundOffer.unavailable_reason === "price_unavailable") return readPayerStrings().underpaidRefundCantBeChecked
  return ""
}

export function describeRefundStatus(refundStatus: OperationStatus): string {
  const payerStrings = readPayerStrings()
  const refundStatusLabels: Record<OperationStatus, string> = {
    pending: payerStrings.refundStatusQueued,
    broadcast: payerStrings.refundStatusSending,
    mined: payerStrings.refundStatusConfirming,
    final: payerStrings.refundStatusSent,
    failed: payerStrings.refundStatusFailed,
    needs_owner: payerStrings.refundStatusChecking,
    waiting_for_float: payerStrings.refundStatusQueued,
  }
  // A status newer than this tab shows as it is.
  return refundStatusLabels[refundStatus] ?? refundStatus
}

// "≈ $5.00 · €4.60"; null without a price to read.
export function describeFiatEquivalents({ estimated_value: { usd, eur } }: PublicInvoice): string | null {
  const fiatParts: string[] = []
  if (usd) fiatParts.push(formatFiatAmount(usd, "USD"))
  if (eur) fiatParts.push(formatFiatAmount(eur, "EUR"))
  return fiatParts.length > 0 ? `≈ ${fiatParts.join(" · ")}` : null
}

// "≈ $1.20": part of the invoice's coin at the quote's price, to the nearest cent, in BigInt; null without a quote.
export function describeUsdEstimate(invoice: PublicInvoice, assetAmount: string): string | null {
  if (!invoice.quote) return null
  const { asset_price_usd: assetPriceUsd } = invoice.quote
  const amountPlaces = countDecimalPlaces(assetAmount)
  const pricePlaces = countDecimalPlaces(assetPriceUsd)
  const product = convertDecimalToBaseUnits(assetAmount, amountPlaces) * convertDecimalToBaseUnits(assetPriceUsd, pricePlaces)
  const productScale = 10n ** BigInt(amountPlaces + pricePlaces)
  const cents = (product * 100n + productScale / 2n) / productScale
  return `≈ ${formatFiatAmount(convertBaseUnitsToDecimal(cents, 2), "USD")}`
}

// Pads exact decimal strings to the same number of places ("23.9831" beside "23.98315" reads "23.98310"), so amounts
// shown side by side line up; never drops a digit.
export function padDecimalsToSamePlaces(decimalTexts: string[]): string[] {
  const placeCount = Math.max(2, ...decimalTexts.map(countDecimalPlaces))
  return decimalTexts.map((decimalText) => {
    const [wholePart, fractionPart = ""] = decimalText.split(".")
    return `${wholePart}.${fractionPart.padEnd(placeCount, "0")}`
  })
}

// The invoice's own amount: its fiat amount, else its USD worth, else the crypto amount asked; null when the site no
// longer lists the coin it asks.
export function describeInvoiceAskedAmount(invoice: PublicInvoice): string | null {
  if (invoiceIsPricedInMoney(invoice)) return formatPrice(invoice.price)
  if (invoice.estimated_value.usd) return formatFiatAmount(invoice.estimated_value.usd, "USD")
  return invoice.amount_due && invoice.asset ? `${formatAmountToSendForDisplay(invoice.amount_due)} ${invoice.asset.symbol}` : null
}

// The seller's `return_url` while nothing is paid or on its way: the screen's one back button. Null once money moved or
// was sent, so leaving never looks like the way to finish paying.
export function readBackToShopUrlBeforePayment(invoice: PublicInvoice, { paymentWasSent = false } = {}): string | null {
  if (!statusIsUnpaid(invoice.status)) return null
  if (paymentWasSent || invoice.payments.length > 0 || invoice.stray_payments.length > 0) return null
  return invoice.return_url
}

// Dates and lists on the payer's pages in the payer's language, through Intl
// (https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Intl). Amounts never come through
// here: crypto stays the exact formatted API string and fiat stays formatFiatAmount's en-US
// "$5.00" in every language, so a fiat figure never uses another decimal mark than the crypto amount beside it
// ("50,00" next to "201.946" could be misread a thousandfold). English keeps the pages' old output.
function formatPayerDateTime(isoTimestamp: string): string {
  const payerLanguageTag = readPayerLanguageTag()
  if (payerLanguageTag === "en") return formatLocalDateTime(isoTimestamp)
  return new Date(isoTimestamp).toLocaleString(payerLanguageTag, { dateStyle: "medium", timeStyle: "short" })
}

// "1.00 USDC and 2.00 POL"; three or more: "a, b and c" (en-GB, which writes no comma before "and"), Intl.ListFormat's
// conjunction elsewhere (https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Intl/ListFormat).
function formatPayerList(listItems: string[]): string {
  const payerLanguageTag = readPayerLanguageTag()
  return new Intl.ListFormat(payerLanguageTag === "en" ? "en-GB" : payerLanguageTag, { style: "long", type: "conjunction" }).format(listItems)
}
