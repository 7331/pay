// The account's event stream, `GET /api/v1/events/stream`, read with fetch because EventSource cannot send Last-Event-ID
// on the first connect (https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource). Ids are random, so a
// reconnect names the last one received, not the largest; the caller dedupes by event id.
import * as z from "zod/mini"

import { findApiError, readApiError } from "@/lib/api_client"
import type { AccountEvent } from "@/lib/api_types"

const defaultReconnectDelayMilliseconds = 3000
const maximumReconnectDelayMilliseconds = 30000
// The server sends a comment line every 15 seconds: a connection this long without a byte is dead, though the browser
// may not notice (a laptop that slept, a network that changed).
const silentConnectionLimitMilliseconds = 45000

export type EventStreamConnectionState = "connecting" | "live" | "reconnecting" | "signed_out" | "too_many_streams"

export interface AccountEventStreamHandlers {
  onAccountEvent(accountEvent: AccountEvent, isCaughtUp: boolean): void
  onCaughtUp(): void
  onConnectionStateChange(connectionState: EventStreamConnectionState): void
}

interface ServerSentEventBlock {
  event: string
  dataLines: string[]
  retry: number | null
}

// One "field: value" block; comments (": ping") and unknown fields are skipped.
function parseServerSentEventBlock(blockText: string): ServerSentEventBlock {
  const message: ServerSentEventBlock = { event: "message", dataLines: [], retry: null }
  for (const line of blockText.split("\n")) {
    if (!line || line.startsWith(":")) continue
    const separatorIndex = line.indexOf(":")
    const fieldName = separatorIndex === -1 ? line : line.slice(0, separatorIndex)
    const fieldValue = separatorIndex === -1 ? "" : line.slice(separatorIndex + 1).replace(/^ /, "")
    if (fieldName === "event") message.event = fieldValue
    else if (fieldName === "data") message.dataLines.push(fieldValue)
    else if (fieldName === "retry" && /^\d+$/.test(fieldValue)) message.retry = Number(fieldValue)
  }
  return message
}

// How one connection ended: the server closed it (maybe naming its own retry delay), or the sign-in is over.
type ConnectionEnding = { kind: "closed"; retryMilliseconds: number | null } | { kind: "signed_out" }

// What the pages read of any event. `type` is any text: a tab opened before a deploy still lists an event newer than it.
const accountEventSchema = z
  .object({
    id: z.string(),
    type: z.string(),
    created_at: z.string(),
    invoice_id: z.nullable(z.string()),
    data: z.object({
      invoice: z.optional(z.object({ id: z.string(), updated_at: z.string() })),
      deposit_address: z.optional(z.object({ id: z.string() })),
    }),
  })
  .check(
    z.refine(({ invoice_id: invoiceId, data }) => invoiceId === null || data.invoice !== undefined, "An invoice's event without the invoice."),
    z.refine(({ type, data }) => !type.startsWith("deposit_address.") || data.deposit_address !== undefined, "A customer address's event without the address."),
  )
const caughtUpSchema = z.object({ latest_event_id: z.nullable(z.string()) })

function isAccountEvent(payload: unknown): payload is AccountEvent {
  const parsedEvent = accountEventSchema.safeParse(payload)
  if (!parsedEvent.success) console.error("The event stream sent an event this page can't read.", parsedEvent.error.issues)
  return parsedEvent.success
}

// Follows the stream until `abortSignal` fires or the session ends.
export async function followAccountEventStream(abortSignal: AbortSignal, handlers: AccountEventStreamHandlers): Promise<void> {
  let lastEventId: string | null = null
  let isCaughtUp = false
  let reconnectDelayMilliseconds = defaultReconnectDelayMilliseconds
  let failedConnectionsInARow = 0

  // Ends the connection when the page leaves or the stream falls silent.
  async function followOneConnection(): Promise<ConnectionEnding> {
    const connectionAbortController = new AbortController()
    const abortConnection = () => connectionAbortController.abort()
    let silenceTimer = window.setTimeout(abortConnection, silentConnectionLimitMilliseconds)
    abortSignal.addEventListener("abort", abortConnection)
    try {
      return await readOneConnection(connectionAbortController.signal, () => {
        failedConnectionsInARow = 0
        window.clearTimeout(silenceTimer)
        silenceTimer = window.setTimeout(abortConnection, silentConnectionLimitMilliseconds)
      })
    } finally {
      window.clearTimeout(silenceTimer)
      abortSignal.removeEventListener("abort", abortConnection)
    }
  }

  async function readOneConnection(connectionSignal: AbortSignal, noteReceivedData: () => void): Promise<ConnectionEnding> {
    const headers: Record<string, string> = { Accept: "text/event-stream" }
    if (lastEventId !== null) headers["Last-Event-ID"] = lastEventId
    const response = await fetch("/api/v1/events/stream", { headers, cache: "no-store", signal: connectionSignal })
    if (response.status === 401) return { kind: "signed_out" }
    if (response.status === 429) throw await readApiError(response)
    if (!response.ok || !response.body) throw new Error(`The server answered ${response.status}.`)
    handlers.onConnectionStateChange("live")
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    let bufferedText = ""
    let retryMilliseconds: number | null = null
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return { kind: "closed", retryMilliseconds }
      noteReceivedData()
      bufferedText = (bufferedText + value).replace(/\r\n?/g, "\n")
      let blockEnd = bufferedText.indexOf("\n\n")
      while (blockEnd !== -1) {
        const message = parseServerSentEventBlock(bufferedText.slice(0, blockEnd))
        bufferedText = bufferedText.slice(blockEnd + 2)
        blockEnd = bufferedText.indexOf("\n\n")
        if (message.retry !== null) retryMilliseconds = message.retry
        if (message.dataLines.length === 0) continue
        const payload: unknown = JSON.parse(message.dataLines.join("\n"))
        if (message.event === "account_event") {
          if (!isAccountEvent(payload)) continue
          lastEventId = payload.id
          handlers.onAccountEvent(payload, isCaughtUp)
        } else if (message.event === "caught_up") {
          isCaughtUp = true
          lastEventId = caughtUpSchema.parse(payload).latest_event_id ?? lastEventId
          handlers.onCaughtUp()
        }
      }
    }
  }

  handlers.onConnectionStateChange("connecting")
  while (!abortSignal.aborted) {
    try {
      const connectionEnding = await followOneConnection()
      if (connectionEnding.kind === "signed_out") {
        handlers.onConnectionStateChange("signed_out")
        return
      }
      reconnectDelayMilliseconds = connectionEnding.retryMilliseconds ?? defaultReconnectDelayMilliseconds
    } catch (streamError) {
      if (abortSignal.aborted) return
      if (findApiError(streamError)?.code === "too_many_event_streams") {
        // A retry would fail the same way until another tab closes.
        handlers.onConnectionStateChange("too_many_streams")
        return
      }
      console.warn("The event stream broke off; it reconnects.", streamError)
      reconnectDelayMilliseconds = Math.min(defaultReconnectDelayMilliseconds * 2 ** failedConnectionsInARow, maximumReconnectDelayMilliseconds)
      failedConnectionsInARow += 1
    }
    if (abortSignal.aborted) return
    handlers.onConnectionStateChange("reconnecting")
    await new Promise((resolve) => setTimeout(resolve, reconnectDelayMilliseconds))
  }
}
