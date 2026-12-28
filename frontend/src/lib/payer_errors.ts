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
function describeMakerWordedApiErrorForPayer(code: string, payerStrings: PayerStrings): string | undefined {
  const sentences: Record<string, string> = {
    too_many_open_invoices: payerStrings.tooManyOpenInvoices,
    public_invoice_capacity_reached: payerStrings.tooManyPeoplePayingNow,
    monero_wallet_missing: payerStrings.linkCantTakePaymentsNow,
    monero_lookahead_exhausted: payerStrings.linkCantTakePaymentsNow,
    monero_wallet_change_conflict: payerStrings.linkCantTakePaymentsNow,
    amount_below_asset_minimum: payerStrings.amountTooSmallForCoin,
  }
  return sentences[code]
}

function describePayerApiError(code: string, apiError: APIError, errorSentences: PayerErrorSentences): string | undefined {
  const sentences: Record<string, string> = {
    network_error: errorSentences.cantReachServer,
    rate_limited: errorSentences.tooManyTries(describeWaitTime(errorSentences, apiError.retryAfterSeconds)),
    validation_error: errorSentences.requestNotValid,
    invoice_not_found: errorSentences.invoiceNotFound,
    asset_already_picked: errorSentences.coinAlreadyPicked,
    invoice_expired: errorSentences.expiredBeforeCoinPicked,
    invoice_cancelled: errorSentences.invoiceWasCancelled,
    quote_blocked_by_refund: errorSentences.refundUnderwayNoMorePayments,
    quote_not_refreshable: errorSentences.cantGetNewPrice,
    asset_not_picked: errorSentences.pickCoinFirst,
    payment_link_not_found: errorSentences.paymentLinkNotFound,
    sold_out: errorSentences.soldOut,
    payment_link_closed: errorSentences.paymentLinkClosed,
    refund_receiver_paid_directly: errorSentences.refundReceiverPaidDirectly,
    refund_too_early: errorSentences.refundOnceTimeToPayIsUp,
    refund_underway: errorSentences.refundAlreadyUnderway,
    invoice_payment_underway: errorSentences.paymentStillConfirming,
    refund_amount_too_large: errorSentences.refundAmountTooLarge,
    nothing_to_refund: errorSentences.nothingToRefund,
    refund_offer_not_found: errorSentences.refundOfferGone,
    refund_offer_used: errorSentences.refundOfferUsed,
    refund_signature_invalid: errorSentences.refundSignatureNotFromPayer,
    price_unavailable: errorSentences.pricesUnavailable,
    service_unavailable: errorSentences.serverCantFinish,
    answer_unreadable: errorSentences.serverCantFinish,
    factory_not_deployed: errorSentences.paymentsNotSetUp,
    chain_not_enabled: errorSentences.networkNotAvailable,
    asset_not_supported: errorSentences.coinNotAvailable,
    monero_sidecar_unavailable: errorSentences.moneroUnavailable,
    chain_kind_not_supported: errorSentences.networkCantDoThis,
    not_found: errorSentences.notHereAnymore,
    internal_error: errorSentences.somethingBrokeOnOurSide,
  }
  return sentences[code]
}

export function describePayerError(error: unknown): string {
  const payerStrings = readPayerStrings()
  const apiError = findApiError(error)
  const code = apiError?.code
  const makerWordedSentence = code && describeMakerWordedApiErrorForPayer(code, payerStrings)
  if (makerWordedSentence) return makerWordedSentence
  const errorSentences = payerStrings.errors
  if (!errorSentences) return describeError(error)
  if (apiError && code) return describePayerApiError(code, apiError, errorSentences) ?? describeError(error)
  return apiError || (error instanceof Error && error.message) ? describeError(error) : errorSentences.somethingWentWrong
}
