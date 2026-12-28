// Calls the JSON API on this origin. Account routes ride on the HttpOnly session cookie the passkey sign-in set; no
// Authorization header anywhere: API tokens are for an account's own server, never the pages.
import * as z from "zod/mini"

import { noteServerDate } from "@/lib/server_clock"

const apiErrorBodySchema = z.object({ detail: z.optional(z.string()), field: z.optional(z.string()) })

export class APIError extends Error {
  readonly code: string | null
  readonly httpStatus: number
  // The request field a `validation_error` names ("price.amount"), else null.
  readonly field: string | null
  // The answer's Retry-After in seconds, when it sent one (a 429: the rate limit, or when the open-link cap frees up).
  readonly retryAfterSeconds: number | null

  constructor(
    message: string,
    {
      code,
      httpStatus,
      field = null,
      retryAfterSeconds = null,
    }: { code: string | null; httpStatus: number; field?: string | null; retryAfterSeconds?: number | null },
  ) {
    super(message)
    this.code = code
    this.httpStatus = httpStatus
    this.field = field
    this.retryAfterSeconds = retryAfterSeconds
  }
}

// The one place that tells an API error from every other failure a `catch` can hold.
export function findApiError(failure: unknown): APIError | null {
  return failure instanceof APIError ? failure : null
}

// A 401: the sign-in ended, so the page refreshes the session and shows the sign-in gate.
export function sessionHasEnded(failure: unknown): boolean {
  return findApiError(failure)?.httpStatus === 401
}

// An error answer, `{"detail": "<code>"}`; one without a readable body still has its status.
export async function readApiError(response: Response): Promise<APIError> {
  let responseJson: unknown
  try {
    responseJson = await response.json()
  } catch (bodyError) {
    console.error(`The server answered ${response.status} without a JSON body.`, bodyError)
  }
  const errorBody = apiErrorBodySchema.safeParse(responseJson).data
  const retryAfterHeader = response.headers.get("Retry-After")
  return new APIError(`The server answered ${response.status}.`, {
    code: errorBody?.detail ?? null,
    httpStatus: response.status,
    field: errorBody?.field ?? null,
    retryAfterSeconds: retryAfterHeader && /^\d+$/.test(retryAfterHeader) ? Number(retryAfterHeader) : null,
  })
}

export async function fetchApiJson<ResponseJson>(
  path: string,
  { method = "GET", body }: { method?: string; body?: unknown } = {},
): Promise<ResponseJson> {
  const headers: Record<string, string> = { Accept: "application/json" }
  if (body !== undefined) headers["Content-Type"] = "application/json"
  const sentAtMilliseconds = Date.now()
  let response: Response
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    })
  } catch {
    throw new APIError("Can't reach the server. Check your connection.", { code: "network_error", httpStatus: 0 })
  }
  noteServerDate(response.headers.get("Date"), { sentAtMilliseconds })
  if (!response.ok) throw await readApiError(response)
  try {
    // A 204 has no body; any other answer without readable JSON is an error, never an empty result.
    return JSON.parse(response.status === 204 ? "null" : await response.text())
  } catch (bodyError) {
    console.error(`The server's answer to ${method} ${path} isn't JSON.`, bodyError)
    throw new APIError("The server's answer couldn't be read. Try again in a minute.", { code: "answer_unreadable", httpStatus: response.status })
  }
}

// Field paths a `validation_error` names ("price.amount"), in the pages' words. A path
// with more parts than listed reads by its longest listed start; a network's setting reads by its own name.
const validationFieldLabels: Record<string, string> = {
  price: "Amount",
  "price.amount": "Amount",
  "price.currency": "Currency",
  chain_id: "Network",
  chain_settings: "Coins and networks",
  asset_symbol: "Coin",
  accepted_assets: "Coins",
  amount: "Amount",
  destination_address: "Receiver address",
  payout_address: "Payout address",
  support_contact: "Support contact",
  username: "Username",
  label: "Passkey name",
  note: "Note",
  order_id: "Order id",
  order_id_prefix: "Order id",
  lifetime_seconds: "Time to pay",
  invoice_lifetime_seconds: "Time to pay",
  required_confirmations: "Confirmations",
  underpaid_open_until: "Top-ups open until",
  quantity: "How many payers",
  return_url: "Back-to-shop link",
  underpayment_tolerance_percent: "Accepted shortfall",
  metadata: "Metadata",
  primary_address: "Primary address",
  private_view_key: "Secret view key",
  to_address: "Refund address",
  nonce: "Refund offer",
  signature: "Signature",
  name: "Token name",
  url: "Webhook URL",
}

// `chain_settings.polygon.accepted_assets` reads as its setting; any other path by its longest labelled start.
function describeValidationField(fieldPath: string): string {
  const pathParts = fieldPath.split(".")
  const settingName = pathParts[0] === "chain_settings" ? pathParts[2] : undefined
  if (settingName) return validationFieldLabels[settingName] ?? settingName.replaceAll("_", " ")
  for (let partCount = pathParts.length; partCount > 0; partCount -= 1) {
    const fieldLabel = validationFieldLabels[pathParts.slice(0, partCount).join(".")]
    if (fieldLabel) return fieldLabel
  }
  return pathParts[0].replaceAll("_", " ")
}

function describeValidationError(fieldPath: string | null): string {
  if (fieldPath === null) return "Something in the form isn't valid. Check it and try again."
  const fieldLabel = describeValidationField(fieldPath)
  return `${fieldLabel[0].toUpperCase()}${fieldLabel.slice(1)} isn't valid.`
}

// A Retry-After as whole seconds under a minute, else whole minutes rounded up; none at all reads as a minute. The
// payer's pages say the same wait in the payer's language (lib/payer_errors.ts).
export function measureWaitTime(retryAfterSeconds: number | null): { unit: "seconds" | "minutes"; count: number } {
  if (!retryAfterSeconds) return { unit: "minutes", count: 1 }
  if (retryAfterSeconds < 60) return { unit: "seconds", count: retryAfterSeconds }
  return { unit: "minutes", count: Math.ceil(retryAfterSeconds / 60) }
}

function describeWaitTime(retryAfterSeconds: number | null): string {
  const waitTime = measureWaitTime(retryAfterSeconds)
  if (waitTime.count === 1) return waitTime.unit === "seconds" ? "a second" : "a minute"
  return `${waitTime.count} ${waitTime.unit}`
}

// A plain sentence for every code the API answers the pages with (the `...ErrorCode` enums in the backend's `enums.py`
// files); a code only an API token's requests can get has none. A code a payer can meet also gets its sentence in the
// payer's language, in lib/payer_errors.ts.
const apiErrorSentences: Record<string, string> = {
  // `/` says when the next one closes (describeInvoiceCreationError); this is the sentence elsewhere.
  too_many_open_invoices: "Too many open links from your network right now. Unpaid links close on their own when their time to pay runs out; try again after that.",
  // The page that makes an invoice knows the currency (describeInvoiceCreationError); this is the sentence elsewhere.
  amount_below_minimum: "Amount: below the smallest invoice this site makes.",
  amount_below_asset_minimum: "Amount: below the smallest amount this coin can be sent in.",
  amount_has_too_many_decimals: "Amount: too many decimals.",
  amount_invalid: "Amount: must be a positive decimal number.",
  crypto_price_needs_one_asset: "Currency: a crypto amount needs exactly one chain and that one asset.",
  no_asset_picked: "Coins: tick at least one coin.",
  monero_with_other_chains: "Coins: a Monero invoice is made on its own, not beside other chains.",
  cursor_invalid: "Cursor: not a cursor this API returned.",
  destination_required: "Paste the receiver's 0x address.",
  destination_is_deposit_address: "That's one of this gateway's own deposit addresses. Use the receiver's own wallet address.",
  destination_is_contract: "Money can't be sent to that address. Use a regular wallet address.",
  destination_not_payable: "Money can't be sent to that address. Use a regular wallet address.",
  invoice_not_found: "This invoice doesn't exist. Check you copied the whole link, or ask the seller to send it again.",
  asset_already_picked: "A coin was already picked for this invoice. Reload the page.",
  invoice_expired: "This invoice has already expired.",
  invoice_cancelled: "This invoice was already cancelled.",
  quote_blocked_by_refund: "A refund is on its way back to you, so this invoice takes no more payments.",
  quote_not_refreshable: "This invoice can't get a new price right now. Reload the page.",
  invoice_has_payment: "Money already came in on this invoice, so it can't be cancelled.",
  invoice_payment_underway: "A payment to this invoice is still being confirmed. Try again once it is.",
  invoice_already_refunded: "A refund went out on this invoice, so it can't be accepted as partly paid.",
  invoice_not_underpaid: "Only an underpaid invoice can be accepted as partly paid.",
  asset_not_picked: "Pick a coin first.",
  deposit_address_not_found: "This customer address doesn't exist on your account. Reload the page.",
  payment_link_not_found: "This link doesn't exist. Check you copied the whole link, or ask the seller to send it again.",
  sold_out: "Sold out.",
  payment_link_closed: "This link is closed.",
  refund_receiver_paid_directly: "This invoice paid the receiver directly, so this site can't send a refund. Ask the receiver to send the money back.",
  refund_too_early: "You can ask for an underpaid amount back once the time to pay is up.",
  refund_underway: "A refund for this invoice is already on its way.",
  refund_amount_too_large: "That's more than can be refunded to that sender.",
  nothing_to_refund: "Nothing on this invoice can be refunded from here.",
  refund_offer_not_found: "That refund offer is gone. Reload the page and try again.",
  refund_offer_used: "That refund offer was already used or has run out. Reload the page and try again.",
  refund_signature_invalid: "The signature isn't from the wallet that paid. Switch to the account that sent the money and try again.",
  sign_up_vpn_not_allowed: "Sign-ups through a VPN, proxy or Tor aren't accepted here. Turn it off and try again.",
  sign_up_data_centre_not_allowed: "Sign-ups from a data-centre network aren't accepted here. Try from your home or phone connection.",
  sign_up_country_not_allowed: "Sign-ups from your country aren't accepted here.",
  sign_up_screening_unavailable: "We couldn't check your network just now. Try again in a minute.",
  price_unavailable: "Prices aren't available right now. Try again in a minute.",
  service_unavailable: "The server can't finish that right now. Try again in a minute.",
  factory_not_deployed: "Payments aren't set up on this network yet.",
  chain_not_enabled: "That network isn't available here.",
  asset_not_supported: "That coin isn't available here.",
  unauthorized: "Sign in with your passkey first.",
  account_gone: "This account no longer exists. Sign up again.",
  account_session_expired: "Your sign-in ended. Sign in with your passkey again.",
  passkey_account_gone: "This passkey's account no longer exists. Sign up again.",
  passkey_unknown: "This passkey isn't registered here, or it was deleted. Pick another passkey, or sign up.",
  payout_address_invalid: "Payout address: a 0x address money can be sent to is required.",
  payout_address_is_deposit_address: "Payout address: that is a deposit address of this gateway.",
  payout_address_unchanged: "Payout address: that is already your payout address.",
  support_contact_invalid: "Support contact: an email address, a Telegram handle like @name (5 to 32 letters, digits or _), or an https:// link.",
  passkey_response_invalid: "The passkey's answer didn't check out. Try again.",
  passkey_challenge_expired: "The passkey check timed out or was already used. Try again.",
  passkey_not_for_this_account: "That passkey belongs to another account. Use one of this account's passkeys.",
  passkey_enrollment_link_not_found: "This passkey link isn't valid. Check it was copied whole, or ask for a new one.",
  passkey_enrollment_link_used: "This passkey link was already used. Ask for a new one.",
  passkey_enrollment_link_expired: "This passkey link has expired. Ask for a new one.",
  passkey_already_registered: "This passkey is already registered here.",
  username_taken: "That username is taken. Pick another.",
  last_passkey: "This is your only passkey. Add another before deleting it.",
  account_passkey_not_found: "That passkey is already gone. Reload the page.",
  api_token_not_found: "That API token is already gone. Reload the page.",
  too_many_api_tokens: "You have the most API tokens an account can have. Revoke one you don't use, then make a new one.",
  webhook_not_set: "Set a webhook URL first.",
  webhook_url_invalid: "Webhook URL: an https:// URL with a host, at most 2048 characters, no spaces, user name, password or #fragment.",
  webhook_url_not_public: "Webhook URL: that address is not on the public internet.",
  discord_webhook_url_invalid: "Webhook URL: a Discord webhook URL, https://discord.com/api/webhooks/<id>/<token> (Copy Webhook URL), optionally with ?thread_id=<thread id>.",
  event_type_not_supported: "There is no sample of that event.",
  schedule_not_found: "That schedule is gone. Reload the page.",
  schedule_cancelled: "This schedule was cancelled, so it can't change anymore.",
  schedule_completed: "This schedule reached its end, so it can't change anymore.",
  schedule_needs_evm_chain: "Repeating invoices aren't made on Monero. Pick another network.",
  too_many_schedules: "You have the most repeating invoices an account can have. Cancel one you don't need, then try again.",
  order_id_prefix_used_by_invoice: "An invoice already has the order id this one's first invoice would get. Pick another, or leave it empty.",
  order_id_prefix_used_by_schedule: "Another repeating invoice already uses that order id. Pick another, or leave it empty.",
  webhook_disabled: "Your server answered 410 Gone, so the webhook is off. Set the URL again to turn it back on.",
  webhook_delivery_not_found: "That delivery is gone. Reload the page.",
  discord_webhook_not_set: "Set a Discord webhook URL first.",
  not_operator_account: "Only the operator's account gets operator alerts.",
  discord_webhook_in_use: "Another account already uses this Discord webhook. Make a new webhook in the channel's settings and paste its URL.",
  monero_address_invalid: "That's not a Monero primary address for this network. Copy the address that starts with 4 (or 5 on stagenet) from your wallet.",
  monero_view_key_mismatch: "That view key belongs to another wallet. Copy the secret view key of this address's wallet.",
  monero_wallet_unchanged: "That's already your Monero wallet.",
  monero_address_taken: "Another account uses this Monero wallet. Use a wallet of your own made for this.",
  monero_wallet_change_conflict: "Your Monero wallet changed at the same moment somewhere else. Reload the page and try again.",
  monero_wallet_missing: "Set a Monero wallet in Settings first.",
  monero_lookahead_exhausted: "Your Monero wallet can't see more unpaid links yet. Widen its lookahead, then tap “I set it” in Settings.",
  monero_sidecar_unavailable: "Monero isn't available right now. Try again in a minute.",
  chain_kind_not_supported: "That network doesn't do this.",
  origin_mismatch: "Account changes only work on this site's own address. Open it there and try again.",
  not_found: "That isn't here anymore. Reload the page.",
  bad_request: "That request couldn't be read. Reload the page and try again.",
  method_not_allowed: "This page is out of date. Reload it and try again.",
  internal_error: "Something broke on our side. Try again in a minute.",
}

function describeApiError({ code, message, field, retryAfterSeconds }: APIError): string {
  switch (code) {
    case "too_many_discord_webhook_changes":
      return `Too many Discord webhook changes today. Wait ${describeWaitTime(retryAfterSeconds)} and try again.`
    case "rate_limited":
      return `Too many tries from your network. Wait ${describeWaitTime(retryAfterSeconds)} and try again.`
    case "public_invoice_capacity_reached":
      return `This site has too many open payment links right now. Wait ${describeWaitTime(retryAfterSeconds)} and try again.`
    case "validation_error":
      return describeValidationError(field)
    default:
      // Without a sentence of its own: `fetchApiJson`'s own message, or "The server answered 418."
      return (code !== null && apiErrorSentences[code]) || message
  }
}

export function describeError(error: unknown): string {
  const apiError = findApiError(error)
  if (apiError) return describeApiError(apiError)
  if (error instanceof Error && error.message) return error.message
  return "Something went wrong."
}
