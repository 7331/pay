import { deploymentIsSandbox } from "@/lib/deployment_mode"

const productionApiOrigin = "https://pay.7331.org"
export const sandboxApiOrigin = "https://pay-sandbox.7331.org"
// On the sandbox every example calls the sandbox, so a copied request never reaches production with a sandbox token,
// and names the sandbox's testnets, which are the only network ids it accepts.
const apiOrigin = deploymentIsSandbox ? sandboxApiOrigin : productionApiOrigin
export const polygonChainId = deploymentIsSandbox ? "polygon_amoy" : "polygon"
export const arbitrumChainId = deploymentIsSandbox ? "arbitrum_sepolia" : "arbitrum"
const apiPathPrefix = "/api/v1"
export const apiBaseUrl = `${apiOrigin}${apiPathPrefix}`
// ruff format's default line length: every Python example is laid out as ruff format lays it out.
const pythonLineLength = 88

// `sdk` is the Python SDK, on the requests that show it; the others call the API directly.
export const codeLanguages = ["sdk", "requests", "aiohttp", "httpx", "curl"] as const
export type CodeLanguage = (typeof codeLanguages)[number]

type APIRequestSpecification = {
  method: "GET" | "POST"
  // Under /api/v1; `{name}` is filled from the value `pathVariables` names for it (a Python constant, a shell variable).
  path: string
  pathVariables?: Record<string, PlaceholderName>
  query?: Record<string, string>
  body?: Record<string, RequestBodyValue>
  authenticated: boolean
  // What the Python examples call their result and their aiohttp coroutine.
  resultName: string
  aiohttpFunctionName: string
}

export type APIRequestExample = Record<Exclude<CodeLanguage, "sdk">, string> & { sdk?: string }

// Amounts stay strings; a count (`quantity`) is a number, a switch (`replace_expired`) a boolean, a coin list
// (`asset_symbols`) a list of strings, and `price` and `accepted_assets` are objects of their own.
type RequestBodyValue = string | number | boolean | string[] | { [name: string]: RequestBodyValue }

// JSON writes `true`, Python `True`; lists and objects are spaced as ruff format writes them.
function formatObjectLiteral(entries: Record<string, RequestBodyValue>, language: "json" | "python"): string {
  const formatValue = (value: RequestBodyValue): string => {
    if (Array.isArray(value)) return `[${value.map((item) => JSON.stringify(item)).join(", ")}]`
    if (typeof value === "object") return formatObjectLiteral(value, language)
    if (typeof value === "boolean" && language === "python") return value ? "True" : "False"
    return JSON.stringify(value)
  }
  return `{${Object.entries(entries).map(([key, value]) => `${JSON.stringify(key)}: ${formatValue(value)}`).join(", ")}}`
}

function buildCurlExample(specification: APIRequestSpecification): string {
  let curlPath = specification.path
  for (const [variableName, shellVariableName] of Object.entries(specification.pathVariables ?? {})) {
    curlPath = curlPath.replace(`{${variableName}}`, `$${shellVariableName}`)
  }
  const url = curlPath.includes("$") ? `"${apiBaseUrl}${curlPath}"` : `${apiBaseUrl}${curlPath}`
  // Plain curl prints the API's error JSON as it is; --fail-with-body only adds an exit code for scripts.
  // A POST with no body says so: without -d, curl sends a GET.
  const lines = [specification.query ? `curl --get ${url}` : specification.method === "POST" && !specification.body ? `curl -X POST ${url}` : `curl ${url}`]
  if (specification.authenticated) lines.push(`  -H "Authorization: Bearer $PAY_API_TOKEN"`)
  if (specification.body) {
    lines.push("  -H 'Content-Type: application/json'", `  -d '${formatObjectLiteral(specification.body, "json")}'`)
  }
  for (const [name, value] of Object.entries(specification.query ?? {})) lines.push(`  --data-urlencode '${name}=${value}'`)
  return lines.join(" \\\n")
}

// What each value the examples read stands for: Python names it in a constant, curl reads the shell variable.
const pythonPlaceholderValues = {
  PAY_API_TOKEN: "pay_tok_...",
  PAY_INVOICE_ID: "inv_...",
  PAY_PAYMENT_LINK_ID: "lnk_...",
  PAY_DEPOSIT_ADDRESS_ID: "sda_...",
  PAY_SCHEDULE_ID: "sch_...",
} as const
type PlaceholderName = keyof typeof pythonPlaceholderValues

function buildPythonPreamble(specification: APIRequestSpecification, clientModule: string): string[] {
  const lines = clientModule === "aiohttp" ? ["import asyncio", ""] : []
  lines.push(`import ${clientModule}`, "")
  const constantNames: PlaceholderName[] = [
    ...(specification.authenticated ? ["PAY_API_TOKEN" as const] : []),
    ...Object.values(specification.pathVariables ?? {}),
  ]
  for (const constantName of constantNames) lines.push(`${constantName} = "${pythonPlaceholderValues[constantName]}"`)
  if (constantNames.length > 0) lines.push("")
  return lines
}

// A keyword argument whose value is a dict literal (`json=`, `params=`): written on one line when it fits, else one
// entry per line with a trailing comma, as ruff format splits it.
type PythonDictArgument = { keyword: string; entries: Record<string, RequestBodyValue> }
type PythonCallArgument = string | PythonDictArgument

function formatPythonArgumentOnOneLine(callArgument: PythonCallArgument): string {
  return typeof callArgument === "string" ? callArgument : `${callArgument.keyword}=${formatObjectLiteral(callArgument.entries, "python")}`
}

function formatPythonArgumentLines(indent: string, callArgument: PythonCallArgument): string[] {
  const oneLine = `${indent}${formatPythonArgumentOnOneLine(callArgument)},`
  if (typeof callArgument === "string" || oneLine.length <= pythonLineLength) return [oneLine]
  return [
    `${indent}${callArgument.keyword}={`,
    ...Object.keys(callArgument.entries).map(
      (key) => `${indent}    ${formatObjectLiteral({ [key]: callArgument.entries[key] }, "python").slice(1, -1)},`,
    ),
    `${indent}},`,
  ]
}

// One line if it fits, else the arguments on one line of their own, else one argument per line.
function formatPythonCall(indent: string, callee: string, callArguments: PythonCallArgument[], suffix: string): string[] {
  const argumentsText = callArguments.map(formatPythonArgumentOnOneLine).join(", ")
  const singleLine = `${indent}${callee}(${argumentsText})${suffix}`
  if (singleLine.length <= pythonLineLength) return [singleLine]
  const argumentsLine = `${indent}    ${argumentsText}`
  if (argumentsLine.length <= pythonLineLength) return [`${indent}${callee}(`, argumentsLine, `${indent})${suffix}`]
  return [
    `${indent}${callee}(`,
    ...callArguments.flatMap((callArgument) => formatPythonArgumentLines(`${indent}    `, callArgument)),
    `${indent})${suffix}`,
  ]
}

function buildPythonRequestArguments(specification: APIRequestSpecification, urlPrefix: string): PythonCallArgument[] {
  let pythonUrl = `${urlPrefix}${specification.path}`
  for (const [variableName, constantName] of Object.entries(specification.pathVariables ?? {})) {
    pythonUrl = pythonUrl.replace(`{${variableName}}`, `{${constantName}}`)
  }
  const requestArguments: PythonCallArgument[] = [specification.pathVariables ? `f"${pythonUrl}"` : `"${pythonUrl}"`]
  if (specification.body) requestArguments.push({ keyword: "json", entries: specification.body })
  if (specification.query) requestArguments.push({ keyword: "params", entries: specification.query })
  return requestArguments
}

const authorizationHeaders = `{"Authorization": f"Bearer {PAY_API_TOKEN}"}`

function buildBlockingPythonExample(specification: APIRequestSpecification, clientModule: "requests" | "httpx"): string {
  const callArguments = buildPythonRequestArguments(specification, apiBaseUrl)
  if (specification.authenticated) callArguments.splice(1, 0, `headers=${authorizationHeaders}`)
  // requests waits forever without a timeout and httpx gives up after 5 seconds; creating an invoice prices every
  // offered chain, which can take longer.
  callArguments.push("timeout=30")
  return [
    ...buildPythonPreamble(specification, clientModule),
    ...formatPythonCall("", `response = ${clientModule}.${specification.method.toLowerCase()}`, callArguments, ""),
    "response.raise_for_status()",
    `${specification.resultName} = response.json()`,
  ].join("\n")
}

function buildAiohttpExample(specification: APIRequestSpecification): string {
  // base_url is the bare origin: aiohttp before 3.11 refuses a base_url with a path.
  const sessionArguments = [`base_url="${apiOrigin}"`]
  if (specification.authenticated) sessionArguments.push(`headers=${authorizationHeaders}`)
  sessionArguments.push("raise_for_status=True")
  const sessionMethod = specification.method.toLowerCase()
  return [
    ...buildPythonPreamble(specification, "aiohttp"),
    "",
    `async def ${specification.aiohttpFunctionName}():`,
    // One parenthesized `async with` for both, as ruff's SIM117 asks.
    "    async with (",
    ...formatPythonCall("        ", "aiohttp.ClientSession", sessionArguments, " as session,"),
    ...formatPythonCall("        ", `session.${sessionMethod}`, buildPythonRequestArguments(specification, apiPathPrefix), " as response,"),
    "    ):",
    "        return await response.json()",
    "",
    "",
    `${specification.resultName} = asyncio.run(${specification.aiohttpFunctionName}())`,
  ].join("\n")
}

function buildApiRequestExample(specification: APIRequestSpecification): APIRequestExample {
  return {
    requests: buildBlockingPythonExample(specification, "requests"),
    aiohttp: buildAiohttpExample(specification),
    httpx: buildBlockingPythonExample(specification, "httpx"),
    curl: buildCurlExample(specification),
  }
}

// A file the API streams (the CSV export): every example writes it to disk a chunk at a time, so a large account's
// export never sits in memory, on the client either.
function buildDownloadExample(specification: APIRequestSpecification, fileName: string): APIRequestExample {
  const requestsArguments = buildPythonRequestArguments(specification, apiBaseUrl)
  if (specification.authenticated) requestsArguments.splice(1, 0, `headers=${authorizationHeaders}`)
  const writeChunks = (indent: string, chunkLoop: string) => [
    `${indent}with open("${fileName}", "wb") as csv_file:`,
    `${indent}    ${chunkLoop}`,
    `${indent}        csv_file.write(chunk)`,
  ]
  const requestsExample = [
    ...buildPythonPreamble(specification, "requests"),
    ...formatPythonCall("", "with requests.get", [...requestsArguments, "stream=True", "timeout=30"], " as response:"),
    "    response.raise_for_status()",
    ...writeChunks("    ", "for chunk in response.iter_content(chunk_size=65536):"),
  ].join("\n")
  const httpxExample = [
    ...buildPythonPreamble(specification, "httpx"),
    ...formatPythonCall("", "with httpx.stream", [`"${specification.method}"`, ...requestsArguments, "timeout=30"], " as response:"),
    "    response.raise_for_status()",
    ...writeChunks("    ", "for chunk in response.iter_bytes():"),
  ].join("\n")
  const sessionArguments = [`base_url="${apiOrigin}"`]
  if (specification.authenticated) sessionArguments.push(`headers=${authorizationHeaders}`)
  sessionArguments.push("raise_for_status=True")
  const aiohttpExample = [
    ...buildPythonPreamble(specification, "aiohttp"),
    "",
    `async def ${specification.aiohttpFunctionName}():`,
    "    async with (",
    ...formatPythonCall("        ", "aiohttp.ClientSession", sessionArguments, " as session,"),
    ...formatPythonCall("        ", `session.${specification.method.toLowerCase()}`, buildPythonRequestArguments(specification, apiPathPrefix), " as response,"),
    "    ):",
    ...writeChunks("        ", "async for chunk in response.content.iter_chunked(65536):"),
    "",
    "",
    `asyncio.run(${specification.aiohttpFunctionName}())`,
  ].join("\n")
  return {
    requests: requestsExample,
    aiohttp: aiohttpExample,
    httpx: httpxExample,
    curl: `${buildCurlExample(specification)} \\\n  -o ${fileName}`,
  }
}

export const listRatesExample = buildApiRequestExample({
  method: "GET", path: "/rates", authenticated: false, resultName: "rates", aiohttpFunctionName: "list_rates",
})

export const exportInvoicesExample = buildDownloadExample({
  method: "GET", path: "/invoices/export.csv",
  query: { created_from: "2026-10-01T00:00:00Z", created_before: "2026-11-01T00:00:00Z" }, authenticated: true,
  resultName: "invoices_csv", aiohttpFunctionName: "export_invoices",
}, "invoices.csv")

export const discoverChainsExample = buildApiRequestExample({
  method: "GET", path: "/chains", authenticated: false, resultName: "chains", aiohttpFunctionName: "list_chains",
})

const fiveDollars = { amount: "5", currency: "USD" }

// The Python SDK's lines; every other request on the page is shown without it.
function buildSdkExample(constantLines: string[], callLines: string[], importLines: string[] = []): string {
  const clientArguments = deploymentIsSandbox ? "PAY_API_TOKEN, base_url=SANDBOX_BASE_URL" : "PAY_API_TOKEN"
  return [
    "from pay_7331.client import PayClient",
    ...importLines,
    ...(deploymentIsSandbox ? ["from pay_7331.transport.api_protocol import SANDBOX_BASE_URL"] : []),
    "",
    `PAY_API_TOKEN = "${pythonPlaceholderValues.PAY_API_TOKEN}"`,
    ...constantLines,
    "",
    `with PayClient(${clientArguments}) as pay:`,
    ...callLines.map((line) => `    ${line}`),
  ].join("\n")
}

export const createInvoiceExample: APIRequestExample = {
  ...buildApiRequestExample({
    method: "POST", path: "/invoices", body: { price: fiveDollars }, authenticated: true,
    resultName: "invoice", aiohttpFunctionName: "create_invoice",
  }),
  sdk: buildSdkExample([], [
    'invoice = pay.invoices.create(price={"amount": "5", "currency": "USD"})',
    "print(invoice.url)",
  ]),
}

export const readInvoiceExample: APIRequestExample = {
  ...buildApiRequestExample({
    method: "GET", path: "/invoices/{invoice_id}", pathVariables: { invoice_id: "PAY_INVOICE_ID" }, authenticated: true,
    resultName: "invoice", aiohttpFunctionName: "read_invoice",
  }),
  sdk: buildSdkExample([`PAY_INVOICE_ID = "${pythonPlaceholderValues.PAY_INVOICE_ID}"`], [
    "invoice = pay.invoices.get(PAY_INVOICE_ID)",
    "if InvoiceChecker().is_paid(invoice):",
    "    ...  # fulfil the order",
  ], ["from pay_7331.invoices.invoice_checker import InvoiceChecker"]),
}

export const findOrderExample = buildApiRequestExample({
  method: "GET", path: "/invoices", query: { order_id: "order-1042" }, authenticated: true,
  resultName: "invoice_page", aiohttpFunctionName: "find_order",
})

export const listCustomerInvoicesExample = buildApiRequestExample({
  method: "GET", path: "/invoices", query: { order_id_prefix: "customer-77:", status: "paid" }, authenticated: true,
  resultName: "invoice_page", aiohttpFunctionName: "list_customer_invoices",
})

export const replaceExpiredOrderExample = buildApiRequestExample({
  method: "POST", path: "/invoices",
  body: { price: fiveDollars, order_id: "order-1042", replace_expired: true }, authenticated: true,
  resultName: "invoice", aiohttpFunctionName: "replace_expired_order",
})

export const shopLinksAndCallbackExample = buildApiRequestExample({
  method: "POST", path: "/invoices",
  body: {
    price: fiveDollars, order_id: "order-1043", return_url: "https://shop.example/cart",
    success_url: "https://shop.example/thanks", callback_url: "https://shop.example/pay-events",
  },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "create_invoice",
})

export const cancelInvoiceExample = buildApiRequestExample({
  method: "POST", path: "/invoices/{invoice_id}/cancel", pathVariables: { invoice_id: "PAY_INVOICE_ID" },
  authenticated: true, resultName: "invoice", aiohttpFunctionName: "cancel_invoice",
})

export const listInvoiceEventsExample = buildApiRequestExample({
  method: "GET", path: "/events", query: { limit: "50" }, authenticated: true,
  resultName: "event_page", aiohttpFunctionName: "list_invoice_events",
})

export const createPaymentLinkExample = buildApiRequestExample({
  method: "POST", path: "/payment-links",
  body: { price: fiveDollars, accepted_assets: { [polygonChainId]: ["USDC", "POL"] }, quantity: 10 }, authenticated: true,
  resultName: "payment_link", aiohttpFunctionName: "create_payment_link",
})

export const closePaymentLinkExample = buildApiRequestExample({
  method: "POST", path: "/payment-links/{payment_link_id}/close", pathVariables: { payment_link_id: "PAY_PAYMENT_LINK_ID" },
  authenticated: true, resultName: "payment_link", aiohttpFunctionName: "close_payment_link",
})

export const createScheduleExample = buildApiRequestExample({
  method: "POST", path: "/schedules",
  body: {
    price: fiveDollars, accepted_assets: { [polygonChainId]: ["USDC"] }, interval: "monthly",
    order_id_prefix: "customer-77-premium", ends_after_invoice_count: 12,
  },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "create_schedule",
})

export const readScheduleExample = buildApiRequestExample({
  method: "GET", path: "/schedules/{schedule_id}", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "read_schedule",
})

export const listScheduleInvoicesExample = buildApiRequestExample({
  method: "GET", path: "/schedules/{schedule_id}/invoices",
  pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "invoice_page", aiohttpFunctionName: "list_schedule_invoices",
})

export const pauseScheduleExample = buildApiRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/pause", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "pause_schedule",
})

export const resumeScheduleExample = buildApiRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/resume", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "resume_schedule",
})

export const cancelScheduleExample = buildApiRequestExample({
  method: "POST", path: "/schedules/{schedule_id}/cancel", pathVariables: { schedule_id: "PAY_SCHEDULE_ID" },
  authenticated: true, resultName: "schedule", aiohttpFunctionName: "cancel_schedule",
})

export const acceptedAssetsExample = `"accepted_assets": {
  "${polygonChainId}": ["USDC", "POL"],
  "${arbitrumChainId}": ["USDC"]
}`

export const choosePaymentOptionExample = buildApiRequestExample({
  method: "POST", path: "/public/invoices/{invoice_id}/payment-option", pathVariables: { invoice_id: "PAY_INVOICE_ID" },
  body: { chain_id: polygonChainId, asset_symbol: "USDC" }, authenticated: false, resultName: "invoice",
  aiohttpFunctionName: "choose_payment_option",
})

export const createDepositAddressExample = buildApiRequestExample({
  method: "POST", path: "/deposit-addresses", body: { customer_reference: "customer-77", chain_id: polygonChainId, asset_symbols: ["USDC"] },
  authenticated: true, resultName: "deposit_address", aiohttpFunctionName: "create_deposit_address",
})

export const readDepositAddressExample = buildApiRequestExample({
  method: "GET", path: "/deposit-addresses/{deposit_address_id}",
  pathVariables: { deposit_address_id: "PAY_DEPOSIT_ADDRESS_ID" }, authenticated: true,
  resultName: "deposit_address", aiohttpFunctionName: "read_deposit_address",
})

export const listDepositAddressesExample = buildApiRequestExample({
  method: "GET", path: "/deposit-addresses", query: { customer_reference_prefix: "customer-" }, authenticated: true,
  resultName: "deposit_address_page", aiohttpFunctionName: "list_deposit_addresses",
})

export const installSdkExample = `pip install "pay-7331 @ git+https://github.com/7331/pay-7331.git#subdirectory=sdk/python"`

export const verifyWebhookWithSdkExample = `from pay_7331.invoices.invoice_checker import InvoiceChecker
from pay_7331.webhook_verifier import WebhookVerifier

PAY_WEBHOOK_SECRET = "whsec_..."
webhook_verifier = WebhookVerifier(PAY_WEBHOOK_SECRET)


def handle_pay_webhook(raw_body: bytes, headers: dict[str, str]):
    # Raises ValueError for a delivery that is not from pay.
    event = webhook_verifier.verify(raw_body, headers=headers, accept_tests=True)
    if not event.is_test and event.invoice is not None and InvoiceChecker().is_paid(event.invoice):
        ...  # fulfil event.invoice.order_id`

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
