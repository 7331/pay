// The JSON the pages build against, named for the pages. Every wire type is an alias of the API's OpenAPI document,
// generated into ./generated/api_schema.ts by `pnpm generate:api-types`; never edit that file by hand. Amounts are
// decimal strings, times ISO 8601 UTC strings.

import type { components } from "@/lib/generated/api_schema"

type ApiSchemas = components["schemas"]

export type InvoiceStatus = ApiSchemas["InvoiceStatus"]
export type ChainAsset = ApiSchemas["ChainAsset"]
export type InvoiceChain = ApiSchemas["InvoiceChain"]
export type ListedChain = ApiSchemas["ListedChainResponse"]
export type ChainListResponse = ApiSchemas["ChainListResponse"]

export type PaymentCheckOutcome = ApiSchemas["PaymentCheckOutcome"]
export type PaymentCheckResponse = ApiSchemas["PaymentCheckResponse"]
export type PaymentOption = ApiSchemas["PaymentOption"]
export type PublicInvoice = ApiSchemas["InvoicePublicResponse"]
export type AccountInvoice = ApiSchemas["InvoiceAccountResponse"]

export type PaymentLinkStatus = ApiSchemas["PaymentLinkStatus"]
export type PublicPaymentLink = ApiSchemas["PaymentLinkPublicResponse"]
export type AccountPaymentLink = ApiSchemas["PaymentLinkAccountResponse"]

export type ScheduleStatus = ApiSchemas["ScheduleStatus"]
export type ScheduleInterval = ApiSchemas["ScheduleInterval"]
export type AccountSchedule = ApiSchemas["ScheduleResponse"]

export type RefundOfferList = ApiSchemas["RefundOfferListResponse"]
export type AccountSession = ApiSchemas["AccountSessionResponse"]
export type AccountChainSettings = ApiSchemas["AccountChainSettingsResponse"]
export type UpdateAccountRequest = ApiSchemas["UpdateAccountRequest"]
export type AccountPasskey = ApiSchemas["AccountPasskeyResponse"]
export type AccountPasskeyList = ApiSchemas["AccountPasskeyListResponse"]
export type AccountApiToken = ApiSchemas["AccountApiTokenResponse"]
export type AccountApiTokenList = ApiSchemas["AccountApiTokenListResponse"]
export type CreatedAccountApiToken = ApiSchemas["CreatedAccountApiTokenResponse"]
export type AccountWebhookDelivery = ApiSchemas["AccountWebhookDeliveryResponse"]
export type WebhookTestEventType = ApiSchemas["WebhookTestEventType"]
export type AccountWebhook = ApiSchemas["AccountWebhookResponse"]
export type ChangedAccountWebhook = ApiSchemas["ChangedAccountWebhookResponse"]
export type AccountDiscordWebhook = ApiSchemas["AccountDiscordWebhookResponse"]

export type DepositAddressPayment = ApiSchemas["DepositAddressPayment"]
export type DepositAddress = ApiSchemas["DepositAddressResponse"]

export type MoneroChainSummary = ApiSchemas["MoneroChainSummary"]
export type AccountMoneroWallet = ApiSchemas["MoneroWallet"]
export type AccountMoneroWalletSettings = ApiSchemas["MoneroWalletSettingsResponse"]

// Account events. The OpenAPI document types every event's `data` as any JSON; these narrow it by `type`, as the
// backend's AccountEventType documents each payload, so a page can switch on `type` and read `data`.
type AccountEventType = ApiSchemas["AccountEventType"]

type AccountEventWithData<EventType extends AccountEventType, InvoiceId extends string | null, EventData> = Omit<
  ApiSchemas["AccountEventResponse"],
  "type" | "invoice_id" | "data"
> & { type: EventType; invoice_id: InvoiceId; data: EventData }

// An invoice's or refund's event: the account's Invoice resource at the change.
type InvoiceAccountEvent = AccountEventWithData<
  Extract<AccountEventType, `invoice.${string}` | `refund.${string}` | "schedule.invoice_created">,
  string,
  { invoice: AccountInvoice }
>

// A deposit address's payment (`payment_received`, `stray_payment`) or sweep (`swept`, `sweep_failed`).
export type DepositAddressAccountEvent = AccountEventWithData<
  Extract<AccountEventType, `deposit_address.${string}`>,
  null,
  {
    deposit_address: DepositAddress
    payment?: DepositAddressPayment
    sweep?: { transaction_hash: string | null; status: string }
  }
>

type PayoutAddressChangedAccountEvent = AccountEventWithData<
  "account.payout_address_changed",
  null,
  { previous_payout_address: string; payout_address: string }
>

// The account set (or changed) its Monero wallet behind a passkey check; ids only.
type MoneroWalletSetAccountEvent = AccountEventWithData<"account.monero_wallet_set", null, { chain_id: string }>

// A passkey added through an operator-minted enrollment link, added or deleted in /settings; no data.
type PasskeyAccountEvent = AccountEventWithData<
  "account.passkey_enrolled_by_link" | "account.passkey_added" | "account.passkey_deleted",
  null,
  Record<string, never>
>

// Something the operator must look at, only on the operator's own account; a reminder carries when the problem first
// opened (both missing on alerts before 2026-10-18); chain_id is null on the host's backup alerts.
export type OperatorAlertAccountEvent = AccountEventWithData<
  "operator.alert",
  null,
  {
    kind: string
    message: string
    problem_key: string
    chain_id: string | null
    invoice_id: string | null
    first_seen_at?: string
    is_reminder?: boolean
  }
>

export type AccountEvent =
  | InvoiceAccountEvent
  | DepositAddressAccountEvent
  | PayoutAddressChangedAccountEvent
  | MoneroWalletSetAccountEvent
  | PasskeyAccountEvent
  | OperatorAlertAccountEvent
