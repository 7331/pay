// The code the developer docs show.
import { buildDownloadExample, buildRequestExample } from "@/pages/developer_docs/request_example_builder"

const polygonChainId = "polygon"
const arbitrumChainId = "arbitrum"
const fiveDollars = { amount: "5", currency: "USD" }
const sdkFiveDollars = 'price={"amount": "5", "currency": "USD"}'

export const sourceCodeURL = "https://github.com/7331/pay-7331"

export const installSdkExample = `pip install "pay-7331 @ git+${sourceCodeURL}.git#subdirectory=sdk/python"`

// The README's steps.
export const runYourOwnExample = `git clone --recurse-submodules ${sourceCodeURL}.git
cd pay-7331
cp .env.example .env
chmod 600 .env
# In .env, set POSTGRES_PASSWORD, PAY_INVOICE_SALT_SEED and PAY_IP_HASH_SALT, then:
docker compose up -d --build --wait   # http://localhost:18080`

export const useYourOwnServerExample = `from pay_7331.client import PayClient

pay = PayClient("pay_tok_...", base_url="https://pay.example.com")`

export const createInvoiceExample = buildRequestExample({
  method: "POST", path: "/invoices", body: { price: fiveDollars }, authenticated: true,
  resultName: "invoice", aiohttpFunctionName: "create_invoice",
  sdkLines: [`invoice = pay.invoices.create(${sdkFiveDollars})`, "print(invoice.url)  # send your customer here"],
})

export const readInvoiceExample = buildRequestExample({
  method: "GET", path: "/invoices/{invoice_id}", pathVariables: { invoice_id: "PAY_INVOICE_ID" }, authenticated: true,
  resultName: "invoice", aiohttpFunctionName: "read_invoice",
  sdkImports: ["from pay_7331.invoice_checker import InvoiceChecker"],
  sdkLines: ["invoice = pay.invoices.get(PAY_INVOICE_ID)", "if InvoiceChecker().is_paid(invoice):", "    ...  # fulfil the order"],
})

export const createShopInvoiceExample = buildRequestExample({
  method: "POST", path: "/invoices",
  body: {
    price: fiveDollars, order_id: "order-1043", return_url: "https://shop.example/cart",
    success_url: "https://shop.example/thanks", callback_url: "https://shop.example/pay-events",
  },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "create_invoice",
  sdkLines: [
    "invoice = pay.invoices.create(",
    `    ${sdkFiveDollars},`,
    '    order_id="order-1043",',
    '    return_url="https://shop.example/cart",',
    '    success_url="https://shop.example/thanks",',
    '    callback_url="https://shop.example/pay-events",',
    ")",
  ],
})

export const findOrderExample = buildRequestExample({
  method: "GET", path: "/invoices", query: { order_id: "order-1042" }, authenticated: true,
  resultName: "invoice_page", aiohttpFunctionName: "find_order",
  sdkLines: ['invoice = pay.invoices.find_by_order_id("order-1042")'],
})

export const listCustomerInvoicesExample = buildRequestExample({
  method: "GET", path: "/invoices", query: { order_id_prefix: "customer-77:", status: "paid" }, authenticated: true,
  resultName: "invoice_page", aiohttpFunctionName: "list_customer_invoices",
  sdkLines: [
    'invoices = pay.invoices.iterate(order_id_prefix="customer-77:", status="paid")',
    "for invoice in invoices:",
    "    print(invoice.order_id, invoice.paid_at)",
  ],
})

export const replaceExpiredOrderExample = buildRequestExample({
  method: "POST", path: "/invoices",
  body: { price: fiveDollars, order_id: "order-1042", replace_expired: true }, authenticated: true,
  resultName: "invoice", aiohttpFunctionName: "replace_expired_order",
  sdkLines: [
    "invoice = pay.invoices.create(",
    `    ${sdkFiveDollars},`,
    '    order_id="order-1042",',
    "    replace_expired=True,",
    ")",
  ],
})

export const cancelInvoiceExample = buildRequestExample({
  method: "POST", path: "/invoices/{invoice_id}/cancel", pathVariables: { invoice_id: "PAY_INVOICE_ID" },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "cancel_invoice",
  sdkLines: ["invoice = pay.invoices.cancel(PAY_INVOICE_ID)"],
})

export const acceptPartialPaymentExample = buildRequestExample({
  method: "POST", path: "/invoices/{invoice_id}/accept-partial-payment", pathVariables: { invoice_id: "PAY_INVOICE_ID" },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "accept_partial_payment",
  sdkLines: ["invoice = pay.invoices.accept_partial_payment(PAY_INVOICE_ID)"],
})

export const exportInvoicesExample = buildDownloadExample({
  method: "GET", path: "/invoices/export.csv",
  query: { created_from: "2026-10-01T00:00:00Z", created_before: "2026-11-01T00:00:00Z" }, authenticated: true,
  resultName: "invoices_csv", aiohttpFunctionName: "export_invoices",
  sdkImports: ["from datetime import datetime, timezone"],
  sdkLines: [
    "csv_chunks = pay.invoices.export_csv(",
    "    created_from=datetime(2026, 10, 1, tzinfo=timezone.utc),",
    "    created_before=datetime(2026, 11, 1, tzinfo=timezone.utc),",
    ")",
    'with open("invoices.csv", "wb") as csv_file:',
    "    csv_file.writelines(csv_chunks)",
  ],
}, "invoices.csv")

export const listEventsExample = buildRequestExample({
  method: "GET", path: "/events", query: { limit: "50" }, authenticated: true,
  resultName: "event_page", aiohttpFunctionName: "list_events",
  sdkLines: ["event_page = pay.events.list(limit=50)"],
})

export const listChainsExample = buildRequestExample({
  method: "GET", path: "/chains", authenticated: false, resultName: "chains", aiohttpFunctionName: "list_chains",
  sdkLines: ["chains = pay.chains.list().items"],
})

export const listRatesExample = buildRequestExample({
  method: "GET", path: "/rates", authenticated: false, resultName: "rates", aiohttpFunctionName: "list_rates",
  sdkLines: ["rates = pay.rates.list().items"],
})

export const chooseCoinsExample = buildRequestExample({
  method: "POST", path: "/invoices",
  body: { price: fiveDollars, accepted_assets: { [polygonChainId]: ["USDC", "POL"], [arbitrumChainId]: ["USDC"] } },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "create_invoice",
  sdkLines: [
    "invoice = pay.invoices.create(",
    `    ${sdkFiveDollars},`,
    `    accepted_assets={"${polygonChainId}": ["USDC", "POL"], "${arbitrumChainId}": ["USDC"]},`,
    ")",
  ],
})

export const choosePaymentOptionExample = buildRequestExample({
  method: "POST", path: "/public/invoices/{invoice_id}/payment-option", pathVariables: { invoice_id: "PAY_INVOICE_ID" },
  body: { chain_id: polygonChainId, asset_symbol: "USDC" }, authenticated: false, resultName: "invoice",
  aiohttpFunctionName: "choose_payment_option",
})

export const createPaymentLinkExample = buildRequestExample({
  method: "POST", path: "/payment-links",
  body: { price: fiveDollars, accepted_assets: { [polygonChainId]: ["USDC", "POL"] }, quantity: 10 }, authenticated: true,
  resultName: "payment_link", aiohttpFunctionName: "create_payment_link",
  sdkLines: [
    "payment_link = pay.payment_links.create(",
    `    ${sdkFiveDollars},`,
    `    accepted_assets={"${polygonChainId}": ["USDC", "POL"]},`,
    "    quantity=10,",
    ")",
    "print(payment_link.url)",
  ],
})

export const readPaymentLinkExample = buildRequestExample({
  method: "GET", path: "/payment-links/{payment_link_id}", pathVariables: { payment_link_id: "PAY_PAYMENT_LINK_ID" },
  authenticated: true, resultName: "payment_link", aiohttpFunctionName: "read_payment_link",
  sdkLines: ["payment_link = pay.payment_links.get(PAY_PAYMENT_LINK_ID)", "print(payment_link.paid_count, payment_link.slots_left)"],
})

export const listPaymentLinkInvoicesExample = buildRequestExample({
  method: "GET", path: "/payment-links/{payment_link_id}/invoices", pathVariables: { payment_link_id: "PAY_PAYMENT_LINK_ID" },
  authenticated: true, resultName: "invoice_page", aiohttpFunctionName: "list_payment_link_invoices",
  sdkLines: ["for invoice in pay.payment_links.iterate_invoices(PAY_PAYMENT_LINK_ID):", "    print(invoice.id, invoice.status)"],
})

export const listPaymentLinksExample = buildRequestExample({
  method: "GET", path: "/payment-links", authenticated: true, resultName: "payment_link_page", aiohttpFunctionName: "list_payment_links",
  sdkLines: ["for payment_link in pay.payment_links.iterate():", "    print(payment_link.url)"],
})

export const closePaymentLinkExample = buildRequestExample({
  method: "POST", path: "/payment-links/{payment_link_id}/close", pathVariables: { payment_link_id: "PAY_PAYMENT_LINK_ID" },
  authenticated: true, resultName: "payment_link", aiohttpFunctionName: "close_payment_link",
  sdkLines: ["payment_link = pay.payment_links.close(PAY_PAYMENT_LINK_ID)"],
})

export const createScheduleExample = buildRequestExample({
  method: "POST", path: "/schedules",
  body: {
    price: fiveDollars, accepted_assets: { [polygonChainId]: ["USDC"] }, interval: "monthly",
    order_id_prefix: "customer-77-premium", ends_after_invoice_count: 12,
  },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "create_schedule",
  sdkLines: [
    "schedule = pay.schedules.create(",
    `    ${sdkFiveDollars},`,
    `    accepted_assets={"${polygonChainId}": ["USDC"]},`,
    '    interval="monthly",',
    '    order_id_prefix="customer-77-premium",',
    "    ends_after_invoice_count=12,",
    ")",
  ],
})

export const readScheduleExample = buildRequestExample({
  method: "GET", path: "/schedules/{schedule_id}", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "read_schedule",
  sdkLines: ["schedule = pay.schedules.get(PAY_SCHEDULE_ID)"],
})

export const listSchedulesExample = buildRequestExample({
  method: "GET", path: "/schedules", authenticated: true, resultName: "schedule_page", aiohttpFunctionName: "list_schedules",
  sdkLines: ["for schedule in pay.schedules.iterate():", "    print(schedule.id, schedule.status)"],
})

export const listScheduleInvoicesExample = buildRequestExample({
  method: "GET", path: "/schedules/{schedule_id}/invoices", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "invoice_page", aiohttpFunctionName: "list_schedule_invoices",
  sdkLines: ["for invoice in pay.schedules.iterate_invoices(PAY_SCHEDULE_ID):", "    print(invoice.order_id, invoice.status)"],
})

export const pauseScheduleExample = buildRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/pause", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "pause_schedule",
  sdkLines: ["schedule = pay.schedules.pause(PAY_SCHEDULE_ID)"],
})

export const resumeScheduleExample = buildRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/resume", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "resume_schedule",
  sdkLines: ["schedule = pay.schedules.resume(PAY_SCHEDULE_ID)"],
})

export const cancelScheduleExample = buildRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/cancel", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "cancel_schedule",
  sdkLines: ["schedule = pay.schedules.cancel(PAY_SCHEDULE_ID)"],
})

export const createDepositAddressExample = buildRequestExample({
  method: "POST", path: "/deposit-addresses", body: { customer_reference: "customer-77", chain_id: polygonChainId, asset_symbols: ["USDC"] },
  authenticated: true, resultName: "deposit_address", aiohttpFunctionName: "create_deposit_address",
  sdkLines: [
    "deposit_address = pay.deposit_addresses.create(",
    '    customer_reference="customer-77",',
    `    chain_id="${polygonChainId}",`,
    '    asset_symbols=["USDC"],',
    ")",
    "print(deposit_address.address)  # show it to your customer",
  ],
})

export const readDepositAddressExample = buildRequestExample({
  method: "GET", path: "/deposit-addresses/{deposit_address_id}",
  pathVariables: { deposit_address_id: "PAY_DEPOSIT_ADDRESS_ID" }, authenticated: true,
  resultName: "deposit_address", aiohttpFunctionName: "read_deposit_address",
  sdkLines: [
    "deposit_address = pay.deposit_addresses.get(PAY_DEPOSIT_ADDRESS_ID)",
    "for payment in deposit_address.payments:",
    "    if payment.is_credited:",
    "        print(payment.id, payment.value_usd)",
  ],
})

export const listDepositAddressesExample = buildRequestExample({
  method: "GET", path: "/deposit-addresses", query: { customer_reference_prefix: "customer-" }, authenticated: true,
  resultName: "deposit_address_page", aiohttpFunctionName: "list_deposit_addresses",
  sdkLines: [
    "for deposit_address in pay.deposit_addresses.iterate(",
    '    customer_reference_prefix="customer-"',
    "):",
    "    print(deposit_address.customer_reference, deposit_address.address)",
  ],
})

export const receiveWebhookExample = `from aiohttp import web
from pay_7331.invoice_checker import InvoiceChecker
from pay_7331.webhook_verifier import WebhookVerifier

webhook_verifier = WebhookVerifier("whsec_...")


async def receive_pay_webhook(request: web.Request) -> web.Response:
    body = await request.read()
    if (event := webhook_verifier.verify(body, headers=request.headers, accept_tests=True)) is None:
        return web.Response(status=400)  # not from us
    invoice = event.invoice
    if invoice and not event.is_test and InvoiceChecker().is_paid(invoice):
        ...  # fulfil invoice.order_id, once: an event can come twice
    return web.Response(status=204)


application = web.Application()
application.add_routes([web.post("/pay-events", receive_pay_webhook)])
web.run_app(application, port=8080)`

export const verifyWebhookExample = `import base64
import hashlib
import hmac
import json
import time

PAY_WEBHOOK_SECRET = "whsec_..."
TIMESTAMP_TOLERANCE_SECONDS = 300


def verify_pay_event(raw_body: bytes, headers: dict[str, str]):
    headers = {name.lower(): value for name, value in headers.items()}
    message_id = headers.get("webhook-id", "")
    timestamp = headers.get("webhook-timestamp", "")
    if not (message_id and timestamp.isascii() and timestamp.isdigit()):
        raise ValueError("webhook headers missing or malformed")
    if abs(int(time.time()) - int(timestamp)) > TIMESTAMP_TOLERANCE_SECONDS:
        raise ValueError("webhook timestamp too old or too new")
    key = base64.b64decode(PAY_WEBHOOK_SECRET.removeprefix("whsec_"))
    signed_content = f"{message_id}.{timestamp}.".encode() + raw_body
    digest = hmac.new(key, signed_content, hashlib.sha256).digest()
    expected_signature = base64.b64encode(digest)
    for signature in headers.get("webhook-signature", "").split():
        version, _, value = signature.partition(",")
        if version == "v1" and hmac.compare_digest(value.encode(), expected_signature):
            return message_id, json.loads(raw_body)
    raise ValueError("webhook signature does not match")`
