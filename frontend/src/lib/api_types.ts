// The JSON the pages build against, named for the pages. Every wire type is an alias of the API's OpenAPI document,
// generated into ./generated/api_schema.ts by `pnpm generate:api-types`; never edit that file by hand. Amounts are
// decimal strings, times ISO 8601 UTC strings.

import type { components } from "@/lib/generated/api_schema"

type APISchemas = components["schemas"]

export type InvoiceStatus = APISchemas["InvoiceStatus"]
export type ChainAsset = APISchemas["ChainAsset"]
export type InvoiceChain = APISchemas["InvoiceChain"]
export type ListedChain = APISchemas["ListedChainResponse"]
export type ChainListResponse = APISchemas["ChainListResponse"]

export type PaymentCheckOutcome = APISchemas["PaymentCheckOutcome"]
export type PaymentCheckResponse = APISchemas["PaymentCheckResponse"]
export type PaymentOption = APISchemas["PaymentOption"]
export type PublicInvoice = APISchemas["InvoicePublicResponse"]
export type AccountInvoice = APISchemas["InvoiceAccountResponse"]
export type AccountInvoicePage = APISchemas["InvoicePageResponse"]

export type PaymentLinkStatus = APISchemas["PaymentLinkStatus"]
export type PublicPaymentLink = APISchemas["PaymentLinkPublicResponse"]
export type AccountPaymentLink = APISchemas["PaymentLinkAccountResponse"]

export type ScheduleStatus = APISchemas["ScheduleStatus"]
export type ScheduleInterval = APISchemas["ScheduleInterval"]
export type AccountSchedule = APISchemas["ScheduleResponse"]

export type RefundOfferList = APISchemas["RefundOfferListResponse"]
export type AccountSession = APISchemas["AccountSessionResponse"]
export type AccountChainSettings = APISchemas["AccountChainSettingsResponse"]
export type UpdateAccountRequest = APISchemas["UpdateAccountRequest"]
export type AccountPasskey = APISchemas["AccountPasskeyResponse"]
export type AccountPasskeyList = APISchemas["AccountPasskeyListResponse"]
export type AccountAPIToken = APISchemas["AccountAPITokenResponse"]
export type AccountAPITokenList = APISchemas["AccountAPITokenListResponse"]
export type CreatedAccountAPIToken = APISchemas["CreatedAccountAPITokenResponse"]
export type AccountWebhookDelivery = APISchemas["AccountWebhookDeliveryResponse"]
export type WebhookTestEventType = APISchemas["WebhookTestEventType"]
export type AccountWebhook = APISchemas["AccountWebhookResponse"]
export type ChangedAccountWebhook = APISchemas["ChangedAccountWebhookResponse"]
export type AccountDiscordWebhook = APISchemas["AccountDiscordWebhookResponse"]

export type DepositAddressPayment = APISchemas["DepositAddressPayment"]
export type DepositAddress = APISchemas["DepositAddressResponse"]

export type MoneroChainSummary = APISchemas["MoneroChainSummary"]
export type AccountMoneroWallet = APISchemas["MoneroWallet"]
export type AccountMoneroWalletSettings = APISchemas["MoneroWalletSettingsResponse"]

export type AccountWebhookFailureReason = APISchemas["AccountWebhookFailureReason"]
export type OperationStatus = APISchemas["OperationStatus"]

// Account events. The OpenAPI document types every event's `data` as any JSON; these narrow it by `type`, as the
// backend's AccountEventType documents each payload, so a page can switch on `type` and read `data`.
type AccountEventType = APISchemas["AccountEventType"]

type AccountEventWithData<EventType extends AccountEventType, InvoiceId extends string | null, EventData> = Omit<
  APISchemas["AccountEventResponse"],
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
// opened (older alerts carry neither field); chain_id is null on the host's backup alerts.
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
