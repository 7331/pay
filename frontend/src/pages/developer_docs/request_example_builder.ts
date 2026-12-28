// Writes one API request as SDK, requests, aiohttp, httpx and curl code, laid out as `ruff format` lays out Python.
import { deploymentIsSandbox } from "@/lib/deployment_mode"

// The sandbox's docs call the sandbox, so a copied request never sends a sandbox token to production.
const apiOrigin = deploymentIsSandbox ? "https://pay-sandbox.7331.org" : "https://pay.7331.org"
const apiPathPrefix = "/api/v1"
const apiBaseUrl = `${apiOrigin}${apiPathPrefix}`
const pythonLineLength = 88
const authorizationHeaders = `{"Authorization": f"Bearer {PAY_API_TOKEN}"}`

export const codeLanguages = ["sdk", "requests", "aiohttp", "httpx", "curl"] as const
export type CodeLanguage = (typeof codeLanguages)[number]
export type APIRequestExample = {
  // "POST /invoices"
  route: string
  // The SDK has no call for a payer's own requests.
  codeByLanguage: Record<Exclude<CodeLanguage, "sdk">, string> & { sdk?: string }
}

// The values you fill in: a constant in Python, a shell variable in curl.
const placeholderValues = {
  PAY_API_TOKEN: "pay_tok_...",
  PAY_INVOICE_ID: "inv_...",
  PAY_PAYMENT_LINK_ID: "lnk_...",
  PAY_DEPOSIT_ADDRESS_ID: "sda_...",
  PAY_SCHEDULE_ID: "sch_...",
} as const
type PlaceholderName = keyof typeof placeholderValues

type RequestBodyValue = string | number | boolean | string[] | { [name: string]: RequestBodyValue }

type APIRequestSpecification = {
  method: "GET" | "POST"
  // Under /api/v1. `{name}` is filled from the placeholder `pathVariables` names for it.
  path: string
  pathVariables?: Record<string, PlaceholderName>
  query?: Record<string, string>
  body?: Record<string, RequestBodyValue>
  authenticated: boolean
  // What to do with `pay`, the SDK's client.
  sdkLines?: string[]
  sdkImports?: string[]
  // The Python variable the answer goes into, and the name of the aiohttp function.
  resultName: string
  aiohttpFunctionName: string
}

type PythonDictArgument = { keyword: string; entries: Record<string, RequestBodyValue> }
type PythonCallArgument = string | PythonDictArgument

function formatPythonValue(value: RequestBodyValue): string {
  if (typeof value === "boolean") return value ? "True" : "False"
  if (Array.isArray(value)) return `[${value.map((item) => JSON.stringify(item)).join(", ")}]`
  if (typeof value !== "object") return JSON.stringify(value)
  return `{${Object.entries(value).map(([key, entryValue]) => `${JSON.stringify(key)}: ${formatPythonValue(entryValue)}`).join(", ")}}`
}

function buildSDKExample({ pathVariables = {}, sdkLines, sdkImports = [] }: APIRequestSpecification): { sdk?: string } {
  if (!sdkLines) return {}
  const placeholderNames: PlaceholderName[] = ["PAY_API_TOKEN", ...Object.values(pathVariables)]
  const lines = [
    ...sdkImports.filter((importLine) => !importLine.includes("pay_7331")),
    ...(sdkImports.some((importLine) => !importLine.includes("pay_7331")) ? [""] : []),
    "from pay_7331.client import PayClient",
    ...sdkImports.filter((importLine) => importLine.includes("pay_7331")),
    ...(deploymentIsSandbox ? ["from pay_7331.transport.api_protocol import SANDBOX_BASE_URL"] : []),
    "",
    ...placeholderNames.map((placeholderName) => `${placeholderName} = "${placeholderValues[placeholderName]}"`),
    "",
    `with PayClient(${deploymentIsSandbox ? "PAY_API_TOKEN, base_url=SANDBOX_BASE_URL" : "PAY_API_TOKEN"}) as pay:`,
    ...sdkLines.map((line) => `    ${line}`),
  ]
  return { sdk: lines.join("\n") }
}

function buildCurlExample({ method, path, pathVariables = {}, query, body, authenticated }: APIRequestSpecification): string {
  let curlPath = path
  for (const [variableName, placeholderName] of Object.entries(pathVariables)) {
    curlPath = curlPath.replace(`{${variableName}}`, `$${placeholderName}`)
  }
  const url = curlPath.includes("$") ? `"${apiBaseUrl}${curlPath}"` : `${apiBaseUrl}${curlPath}`
  let command = "curl"
  if (query) command = "curl --get"
  // Without -d, curl sends a GET unless told otherwise.
  else if (method === "POST" && !body) command = "curl -X POST"
  const lines = [`${command} ${url}`]
  if (authenticated) lines.push(`  -H "Authorization: Bearer $PAY_API_TOKEN"`)
  if (body) lines.push("  -H 'Content-Type: application/json'", `  -d '${JSON.stringify(body)}'`)
  for (const [name, value] of Object.entries(query ?? {})) lines.push(`  --data-urlencode '${name}=${value}'`)
  return lines.join(" \\\n")
}

function buildPythonPreamble({ authenticated, pathVariables = {} }: APIRequestSpecification, clientModule: string): string[] {
  const placeholderNames = Object.values(pathVariables)
  if (authenticated) placeholderNames.unshift("PAY_API_TOKEN")
  return [
    ...(clientModule === "aiohttp" ? ["import asyncio", ""] : []),
    `import ${clientModule}`,
    "",
    ...placeholderNames.map((placeholderName) => `${placeholderName} = "${placeholderValues[placeholderName]}"`),
    ...(placeholderNames.length > 0 ? [""] : []),
  ]
}

function formatPythonArgument(callArgument: PythonCallArgument): string {
  return typeof callArgument === "string" ? callArgument : `${callArgument.keyword}=${formatPythonValue(callArgument.entries)}`
}

// A dict that does not fit on the line gets one entry per line, and so does a dict inside it.
function formatPythonEntryLines(indent: string, prefix: string, value: RequestBodyValue): string[] {
  const oneLine = `${indent}${prefix}${formatPythonValue(value)},`
  if (typeof value !== "object" || Array.isArray(value) || oneLine.length <= pythonLineLength) return [oneLine]
  return [
    `${indent}${prefix}{`,
    ...Object.entries(value).flatMap(([key, entryValue]) => formatPythonEntryLines(`${indent}    `, `${JSON.stringify(key)}: `, entryValue)),
    `${indent}},`,
  ]
}

function formatPythonArgumentLines(indent: string, callArgument: PythonCallArgument): string[] {
  if (typeof callArgument === "string") return [`${indent}${callArgument},`]
  return formatPythonEntryLines(indent, `${callArgument.keyword}=`, callArgument.entries)
}

// One line if it fits, else the arguments on a line of their own, else one argument per line.
function formatPythonCall(indent: string, callee: string, callArguments: PythonCallArgument[], suffix = ""): string[] {
  const argumentsText = callArguments.map(formatPythonArgument).join(", ")
  const singleLine = `${indent}${callee}(${argumentsText})${suffix}`
  if (singleLine.length <= pythonLineLength) return [singleLine]
  const argumentsLine = `${indent}    ${argumentsText}`
  const argumentLines =
    argumentsLine.length <= pythonLineLength
      ? [argumentsLine]
      : callArguments.flatMap((callArgument) => formatPythonArgumentLines(`${indent}    `, callArgument))
  return [`${indent}${callee}(`, ...argumentLines, `${indent})${suffix}`]
}

function buildPythonURL({ path, pathVariables }: APIRequestSpecification, urlPrefix: string): string {
  let url = `${urlPrefix}${path}`
  for (const [variableName, placeholderName] of Object.entries(pathVariables ?? {})) {
    url = url.replace(`{${variableName}}`, `{${placeholderName}}`)
  }
  return pathVariables ? `f"${url}"` : `"${url}"`
}

function buildPayloadArguments({ body, query }: APIRequestSpecification): PythonDictArgument[] {
  return [...(body ? [{ keyword: "json", entries: body }] : []), ...(query ? [{ keyword: "params", entries: query }] : [])]
}

function buildBlockingCallArguments(specification: APIRequestSpecification): PythonCallArgument[] {
  return [
    buildPythonURL(specification, apiBaseUrl),
    ...(specification.authenticated ? [`headers=${authorizationHeaders}`] : []),
    ...buildPayloadArguments(specification),
  ]
}

// requests waits forever without a timeout and httpx gives up after 5 seconds, which making an invoice can take.
function buildBlockingExample(specification: APIRequestSpecification, clientModule: "requests" | "httpx"): string {
  return [
    ...buildPythonPreamble(specification, clientModule),
    ...formatPythonCall("", `response = ${clientModule}.${specification.method.toLowerCase()}`, [...buildBlockingCallArguments(specification), "timeout=30"]),
    "response.raise_for_status()",
    `${specification.resultName} = response.json()`,
  ].join("\n")
}

function buildAiohttpExample(specification: APIRequestSpecification, { responseLines, runLine }: { responseLines: string[]; runLine: string }): string {
  const sessionArguments = [
    // The bare origin: aiohttp before 3.11 takes no base_url with a path.
    `base_url="${apiOrigin}"`,
    ...(specification.authenticated ? [`headers=${authorizationHeaders}`] : []),
    "raise_for_status=True",
  ]
  const requestArguments = [buildPythonURL(specification, apiPathPrefix), ...buildPayloadArguments(specification)]
  return [
    ...buildPythonPreamble(specification, "aiohttp"),
    "",
    `async def ${specification.aiohttpFunctionName}():`,
    "    async with (",
    ...formatPythonCall("        ", "aiohttp.ClientSession", sessionArguments, " as session,"),
    ...formatPythonCall("        ", `session.${specification.method.toLowerCase()}`, requestArguments, " as response,"),
    "    ):",
    ...responseLines.map((line) => `        ${line}`),
    "",
    "",
    runLine,
  ].join("\n")
}

export function buildRequestExample(specification: APIRequestSpecification): APIRequestExample {
  return {
    route: `${specification.method} ${specification.path}`,
    codeByLanguage: {
      ...buildSDKExample(specification),
      requests: buildBlockingExample(specification, "requests"),
      aiohttp: buildAiohttpExample(specification, {
        responseLines: ["return await response.json()"],
        runLine: `${specification.resultName} = asyncio.run(${specification.aiohttpFunctionName}())`,
      }),
      httpx: buildBlockingExample(specification, "httpx"),
      curl: buildCurlExample(specification),
    },
  }
}

// Writes the file to disk piece by piece, so a large export never sits in memory.
export function buildDownloadExample(specification: APIRequestSpecification, fileName: string): APIRequestExample {
  const openLine = `with open("${fileName}", "wb") as csv_file:`
  const buildBlockingDownload = (clientModule: "requests" | "httpx", callLines: string[], chunks: string) =>
    [
      ...buildPythonPreamble(specification, clientModule),
      ...callLines,
      ...["response.raise_for_status()", openLine, `    csv_file.writelines(${chunks})`].map((line) => `    ${line}`),
    ].join("\n")
  const callArguments = buildBlockingCallArguments(specification)
  return {
    route: `${specification.method} ${specification.path}`,
    codeByLanguage: {
      ...buildSDKExample(specification),
      requests: buildBlockingDownload(
        "requests",
        formatPythonCall("", "with requests.get", [...callArguments, "stream=True", "timeout=30"], " as response:"),
        "response.iter_content(chunk_size=65536)",
      ),
      aiohttp: buildAiohttpExample(specification, {
        responseLines: [openLine, "    async for chunk in response.content.iter_chunked(65536):", "        csv_file.write(chunk)"],
        runLine: `asyncio.run(${specification.aiohttpFunctionName}())`,
      }),
      httpx: buildBlockingDownload(
        "httpx",
        formatPythonCall("", "with httpx.stream", [`"${specification.method}"`, ...callArguments, "timeout=30"], " as response:"),
        "response.iter_bytes()",
      ),
      curl: `${buildCurlExample(specification)} \\\n  -o ${fileName}`,
    },
  }
}
