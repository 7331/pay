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
function describeApiError(apiError: APIError): string {
  switch (apiError.code) {
    case "network_error":
    case "answer_unreadable":
      return apiError.message
    case "too_many_discord_webhook_changes":
      return `Too many Discord webhook changes today. Wait ${describeWaitTime(apiError.retryAfterSeconds)} and try again.`
    case "rate_limited":
      return `Too many tries from your network. Wait ${describeWaitTime(apiError.retryAfterSeconds)} and try again.`
    case "too_many_open_invoices":
      // `/` says when the next one closes (lib/invoice_creation_errors.ts); this is the sentence elsewhere.
      return "Too many open links from your network right now. Unpaid links close on their own when their time to pay runs out; try again after that."
    case "public_invoice_capacity_reached":
      return `This site has too many open payment links right now. Wait ${describeWaitTime(apiError.retryAfterSeconds)} and try again.`
    case "validation_error":
      return describeValidationError(apiError.field)
    case "amount_below_minimum":
      // The page that makes an invoice knows the currency (lib/invoice_creation_errors.ts); this is the sentence elsewhere.
      return "Amount: below the smallest invoice this site makes."
    case "amount_below_asset_minimum":
      return "Amount: below the smallest amount this coin can be sent in."
    case "amount_has_too_many_decimals":
      return "Amount: too many decimals."
    case "amount_invalid":
      return "Amount: must be a positive decimal number."
    case "crypto_price_needs_one_asset":
      return "Currency: a crypto amount needs exactly one chain and that one asset."
    case "no_asset_picked":
      return "Coins: tick at least one coin."
    case "monero_with_other_chains":
      return "Coins: a Monero invoice is made on its own, not beside other chains."
    case "cursor_invalid":
      return "Cursor: not a cursor this API returned."
    case "destination_required":
      return "Paste the receiver's 0x address."
    case "destination_is_deposit_address":
      return "That's one of this gateway's own deposit addresses. Use the receiver's own wallet address."
    case "destination_is_contract":
    case "destination_not_payable":
      return "Money can't be sent to that address. Use a regular wallet address."
    case "invoice_not_found":
      return "This invoice doesn't exist. Check you copied the whole link, or ask the seller to send it again."
    case "asset_already_picked":
      return "A coin was already picked for this invoice. Reload the page."
    case "invoice_expired":
      return "This invoice has already expired."
    case "invoice_cancelled":
      return "This invoice was already cancelled."
    case "quote_blocked_by_refund":
      return "A refund is on its way back to you, so this invoice takes no more payments."
    case "quote_not_refreshable":
      return "This invoice can't get a new price right now. Reload the page."
    case "invoice_has_payment":
      return "Money already came in on this invoice, so it can't be cancelled."
    case "invoice_payment_underway":
      return "A payment to this invoice is still being confirmed. Try again once it is."
    case "invoice_already_refunded":
      return "A refund went out on this invoice, so it can't be accepted as partly paid."
    case "invoice_not_underpaid":
      return "Only an underpaid invoice can be accepted as partly paid."
    case "asset_not_picked":
      return "Pick a coin first."
    case "deposit_address_not_found":
      return "This customer address doesn't exist on your account. Reload the page."
    case "payment_link_not_found":
      return "This link doesn't exist. Check you copied the whole link, or ask the seller to send it again."
    case "sold_out":
      return "Sold out."
    case "payment_link_closed":
      return "This link is closed."
    case "refund_receiver_paid_directly":
      return "This invoice paid the receiver directly, so this site can't send a refund. Ask the receiver to send the money back."
    case "refund_too_early":
      return "You can ask for an underpaid amount back once the time to pay is up."
    case "refund_underway":
      return "A refund for this invoice is already on its way."
    case "refund_amount_too_large":
      return "That's more than can be refunded to that sender."
    case "nothing_to_refund":
      return "Nothing on this invoice can be refunded from here."
    case "refund_offer_not_found":
      return "That refund offer is gone. Reload the page and try again."
    case "refund_offer_used":
      return "That refund offer was already used or has run out. Reload the page and try again."
    case "refund_signature_invalid":
      return "The signature isn't from the wallet that paid. Switch to the account that sent the money and try again."
    case "sign_up_vpn_not_allowed":
      return "Sign-ups through a VPN, proxy or Tor aren't accepted here. Turn it off and try again."
    case "sign_up_data_centre_not_allowed":
      return "Sign-ups from a data-centre network aren't accepted here. Try from your home or phone connection."
    case "sign_up_country_not_allowed":
      return "Sign-ups from your country aren't accepted here."
    case "sign_up_screening_unavailable":
      return "We couldn't check your network just now. Try again in a minute."
    case "price_unavailable":
      return "Prices aren't available right now. Try again in a minute."
    case "service_unavailable":
      return "The server can't finish that right now. Try again in a minute."
    case "factory_not_deployed":
      return "Payments aren't set up on this network yet."
    case "chain_not_enabled":
      return "That network isn't available here."
    case "asset_not_supported":
      return "That coin isn't available here."
    case "unauthorized":
      return "Sign in with your passkey first."
    case "account_gone":
      return "This account no longer exists. Sign up again."
    case "account_session_expired":
      return "Your sign-in ended. Sign in with your passkey again."
    case "passkey_account_gone":
      return "This passkey's account no longer exists. Sign up again."
    case "passkey_unknown":
      return "This passkey isn't registered here, or it was deleted. Pick another passkey, or sign up."
    case "payout_address_invalid":
      return "Payout address: a 0x address money can be sent to is required."
    case "payout_address_is_deposit_address":
      return "Payout address: that is a deposit address of this gateway."
    case "payout_address_unchanged":
      return "Payout address: that is already your payout address."
    case "support_contact_invalid":
      return "Support contact: an email address, a Telegram handle like @name (5 to 32 letters, digits or _), or an https:// link."
    case "passkey_response_invalid":
      return "The passkey's answer didn't check out. Try again."
    case "passkey_challenge_expired":
      return "The passkey check timed out or was already used. Try again."
    case "passkey_not_for_this_account":
      return "That passkey belongs to another account. Use one of this account's passkeys."
    case "passkey_enrollment_link_not_found":
      return "This passkey link isn't valid. Check it was copied whole, or ask for a new one."
    case "passkey_enrollment_link_used":
      return "This passkey link was already used. Ask for a new one."
    case "passkey_enrollment_link_expired":
      return "This passkey link has expired. Ask for a new one."
    case "passkey_already_registered":
      return "This passkey is already registered here."
    case "username_taken":
      return "That username is taken. Pick another."
    case "last_passkey":
      return "This is your only passkey. Add another before deleting it."
    case "account_passkey_not_found":
      return "That passkey is already gone. Reload the page."
    case "api_token_not_found":
      return "That API token is already gone. Reload the page."
    case "too_many_api_tokens":
      return "You have the most API tokens an account can have. Revoke one you don't use, then make a new one."
    case "webhook_not_set":
      return "Set a webhook URL first."
    case "webhook_url_invalid":
      return "Webhook URL: an https:// URL with a host, at most 2048 characters, no spaces, user name, password or #fragment."
    case "webhook_url_not_public":
      return "Webhook URL: that address is not on the public internet."
    case "discord_webhook_url_invalid":
      return "Webhook URL: a Discord webhook URL, https://discord.com/api/webhooks/<id>/<token> (Copy Webhook URL), optionally with ?thread_id=<thread id>."
    case "event_type_not_supported":
      return "There is no sample of that event."
    case "schedule_not_found":
      return "That schedule is gone. Reload the page."
    case "schedule_cancelled":
      return "This schedule was cancelled, so it can't change anymore."
    case "schedule_completed":
      return "This schedule reached its end, so it can't change anymore."
    case "schedule_needs_evm_chain":
      return "Repeating invoices aren't made on Monero. Pick another network."
    case "too_many_schedules":
      return "You have the most repeating invoices an account can have. Cancel one you don't need, then try again."
    case "order_id_prefix_used_by_invoice":
      return "An invoice already has the order id this one's first invoice would get. Pick another, or leave it empty."
    case "order_id_prefix_used_by_schedule":
      return "Another repeating invoice already uses that order id. Pick another, or leave it empty."
    case "webhook_disabled":
      return "Your server answered 410 Gone, so the webhook is off. Set the URL again to turn it back on."
    case "webhook_delivery_not_found":
      return "That delivery is gone. Reload the page."
    case "discord_webhook_not_set":
      return "Set a Discord webhook URL first."
    case "not_operator_account":
      return "Only the operator's account gets operator alerts."
    case "discord_webhook_in_use":
      return "Another account already uses this Discord webhook. Make a new webhook in the channel's settings and paste its URL."
    case "monero_address_invalid":
      return "That's not a Monero primary address for this network. Copy the address that starts with 4 (or 5 on stagenet) from your wallet."
    case "monero_view_key_mismatch":
      return "That view key belongs to another wallet. Copy the secret view key of this address's wallet."
    case "monero_wallet_unchanged":
      return "That's already your Monero wallet."
    case "monero_address_taken":
      return "Another account uses this Monero wallet. Use a wallet of your own made for this."
    case "monero_wallet_change_conflict":
      return "Your Monero wallet changed at the same moment somewhere else. Reload the page and try again."
    case "monero_wallet_missing":
      return "Set a Monero wallet in Settings first."
    case "monero_lookahead_exhausted":
      return "Your Monero wallet can't see more unpaid links yet. Widen its lookahead, then tap “I set it” in Settings."
    case "monero_sidecar_unavailable":
      return "Monero isn't available right now. Try again in a minute."
    case "chain_kind_not_supported":
      return "That network doesn't do this."
    case "origin_mismatch":
      return "Account changes only work on this site's own address. Open it there and try again."
    case "not_found":
      return "That isn't here anymore. Reload the page."
    case "bad_request":
      return "That request couldn't be read. Reload the page and try again."
    case "method_not_allowed":
      return "This page is out of date. Reload it and try again."
    case "internal_error":
      return "Something broke on our side. Try again in a minute."
    default:
      return apiError.message
  }
}

export function describeError(error: unknown): string {
  const apiError = findApiError(error)
  if (apiError) return describeApiError(apiError)
  if (error instanceof Error && error.message) return error.message
  return "Something went wrong."
}
