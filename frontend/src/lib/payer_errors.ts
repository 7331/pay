// The API errors a payer can meet on `/i/` and `/l/`, as plain sentences in the payer's language. English is
// `describeError` itself (lib/api_client.ts keeps the one English list) except for the few codes whose sentence there
// speaks to the maker; another language maps the codes a payer can get, and anything else (an account-only
// code) keeps describeError's English rather than a vaguer sentence.
import { type APIError, describeError, findApiError, measureWaitTime } from "@/lib/api_client"
import { readPayerStrings } from "@/lib/payer_language"
import type { PayerErrorSentences, PayerStrings } from "@/lib/payer_strings/payer_strings_type"

function describeWaitTime(errorSentences: PayerErrorSentences, retryAfterSeconds: number | null): string {
  const waitTime = measureWaitTime(retryAfterSeconds)
  if (waitTime.unit === "seconds") return waitTime.count === 1 ? errorSentences.waitOneSecond : errorSentences.waitSeconds(waitTime.count)
  return waitTime.count === 1 ? errorSentences.waitOneMinute : errorSentences.waitMinutes(waitTime.count)
}

// Codes whose describeError sentence is for the maker ("Set a Monero wallet in Settings first."), in every language.
function describeMakerWordedApiErrorForPayer(payerStrings: PayerStrings, apiError: APIError): string | null {
  switch (apiError.code) {
    case "too_many_open_invoices":
      return payerStrings.tooManyOpenInvoices
    case "public_invoice_capacity_reached":
      return payerStrings.tooManyPeoplePayingNow
    case "monero_wallet_missing":
    case "monero_lookahead_exhausted":
    case "monero_wallet_change_conflict":
      return payerStrings.linkCantTakePaymentsNow
    case "amount_below_asset_minimum":
      return payerStrings.amountTooSmallForCoin
    default:
      return null
  }
}

function describePayerApiError(errorSentences: PayerErrorSentences, apiError: APIError): string | null {
  switch (apiError.code) {
    case "network_error":
      return errorSentences.cantReachServer
    case "rate_limited":
      return errorSentences.tooManyTries(describeWaitTime(errorSentences, apiError.retryAfterSeconds))
    case "validation_error":
      return errorSentences.requestNotValid
    case "invoice_not_found":
      return errorSentences.invoiceNotFound
    case "asset_already_picked":
      return errorSentences.coinAlreadyPicked
    case "invoice_expired":
      return errorSentences.expiredBeforeCoinPicked
    case "invoice_cancelled":
      return errorSentences.invoiceWasCancelled
    case "quote_blocked_by_refund":
      return errorSentences.refundUnderwayNoMorePayments
    case "quote_not_refreshable":
      return errorSentences.cantGetNewPrice
    case "asset_not_picked":
      return errorSentences.pickCoinFirst
    case "payment_link_not_found":
      return errorSentences.paymentLinkNotFound
    case "sold_out":
      return errorSentences.soldOut
    case "payment_link_closed":
      return errorSentences.paymentLinkClosed
    case "refund_receiver_paid_directly":
      return errorSentences.refundReceiverPaidDirectly
    case "refund_too_early":
      return errorSentences.refundOnceTimeToPayIsUp
    case "refund_underway":
      return errorSentences.refundAlreadyUnderway
    case "invoice_payment_underway":
      return errorSentences.paymentStillConfirming
    case "refund_amount_too_large":
      return errorSentences.refundAmountTooLarge
    case "nothing_to_refund":
      return errorSentences.nothingToRefund
    case "refund_offer_not_found":
      return errorSentences.refundOfferGone
    case "refund_offer_used":
      return errorSentences.refundOfferUsed
    case "refund_signature_invalid":
      return errorSentences.refundSignatureNotFromPayer
    case "price_unavailable":
      return errorSentences.pricesUnavailable
    case "service_unavailable":
    case "answer_unreadable":
      return errorSentences.serverCantFinish
    case "factory_not_deployed":
      return errorSentences.paymentsNotSetUp
    case "chain_not_enabled":
      return errorSentences.networkNotAvailable
    case "asset_not_supported":
      return errorSentences.coinNotAvailable
    case "monero_sidecar_unavailable":
      return errorSentences.moneroUnavailable
    case "chain_kind_not_supported":
      return errorSentences.networkCantDoThis
    case "not_found":
      return errorSentences.notHereAnymore
    case "internal_error":
      return errorSentences.somethingBrokeOnOurSide
    default:
      return null
  }
}

export function describePayerError(error: unknown): string {
  const payerStrings = readPayerStrings()
  const apiError = findApiError(error)
  if (apiError) {
    const payerSentence = describeMakerWordedApiErrorForPayer(payerStrings, apiError)
    if (payerSentence) return payerSentence
  }
  const errorSentences = payerStrings.errors
  if (!errorSentences) return describeError(error)
  if (apiError) return describePayerApiError(errorSentences, apiError) ?? describeError(error)
  if (error instanceof Error && error.message) return error.message
  return errorSentences.somethingWentWrong
}
