// The payer's invoice, polled every 3 s only while it can still change and only while the tab is visible.
// Actions on the page hand their answer to `applyInvoiceAndResumePolling`, so the screen updates
// at once and polling picks up again if the invoice can still change.
import { useCallback, useEffect, useRef, useState } from "react"

import { fetchApiJson, findApiError } from "@/lib/api_client"
import type { PublicInvoice } from "@/lib/api_types"
import { describePayerError } from "@/lib/payer_errors"
import { readPayerStrings } from "@/lib/payer_language"
import { millisecondsUntil } from "@/lib/time_formatting"

const invoicePollIntervalMilliseconds = 3000
const statusesThatCanChange = new Set(["awaiting_asset", "awaiting_payment", "confirming", "underpaid"])
const pollingAfterClosingMilliseconds = 10 * 60 * 1000
const refundStatusesStillMoving = new Set(["pending", "broadcast", "mined", "waiting_for_float"])

// An underpaid invoice keeps its status once closed: a while later only a reload shows what the seller settles.
function invoiceClosedLongAgo(invoice: PublicInvoice): boolean {
  return invoice.closed_at !== null && millisecondsUntil(invoice.closed_at) < -pollingAfterClosingMilliseconds
}

function invoiceNeedsPolling(invoice: PublicInvoice): boolean {
  if (!invoiceClosedLongAgo(invoice) && statusesThatCanChange.has(invoice.status)) return true
  if (invoice.stray_payments.some((strayPayment) => !strayPayment.is_final)) return true
  return invoice.refunds.some((refund) => refundStatusesStillMoving.has(refund.status))
}

export function publicInvoiceApiPath(invoiceId: string, suffix = ""): string {
  return `/api/v1/public/invoices/${encodeURIComponent(invoiceId)}${suffix}`
}

export interface PageLoadError {
  // The link itself is wrong (malformed, or nothing behind it); else the network or the server failed and trying again helps.
  linkIsDead: boolean
  message: string
}

export function useInvoicePolling(invoiceId: string) {
  const [invoice, setInvoice] = useState<PublicInvoice | null>(null)
  const [loadError, setLoadError] = useState<PageLoadError | null>(null)
  const [connectionProblemMessage, setConnectionProblemMessage] = useState("")
  const latestInvoice = useRef<PublicInvoice | null>(null)
  const latestInvoiceJsonText = useRef("")
  const scheduleNextPoll = useRef<() => void>(() => undefined)
  // Reads are numbered as they leave: one that left before the newest shown answer is older than it and is dropped.
  const newestReadNumber = useRef(0)
  const newestShownReadNumber = useRef(0)

  // A poll that changes nothing keeps the same object, so nothing re-renders.
  const applyInvoice = useCallback((nextInvoice: PublicInvoice) => {
    setConnectionProblemMessage("")
    const nextInvoiceJsonText = JSON.stringify(nextInvoice)
    if (nextInvoiceJsonText === latestInvoiceJsonText.current) return
    latestInvoiceJsonText.current = nextInvoiceJsonText
    latestInvoice.current = nextInvoice
    setInvoice(nextInvoice)
  }, [])

  useEffect(() => {
    let pollTimer: number | undefined
    let isCurrent = true

    async function loadInvoiceAndScheduleNextPoll() {
      window.clearTimeout(pollTimer)
      newestReadNumber.current += 1
      const readNumber = newestReadNumber.current
      try {
        const loadedInvoice = await fetchApiJson<PublicInvoice>(publicInvoiceApiPath(invoiceId))
        if (!isCurrent) return
        if (readNumber > newestShownReadNumber.current) {
          newestShownReadNumber.current = readNumber
          applyInvoice(loadedInvoice)
        }
      } catch (readError) {
        if (!isCurrent || readNumber <= newestShownReadNumber.current) return
        if (!latestInvoice.current) {
          // A malformed id (400) or a missing invoice (404) won't fix itself: say so in plain words and stop; a
          // network error is worth retrying.
          const httpStatus = findApiError(readError)?.httpStatus
          if (httpStatus === 400 || httpStatus === 404) {
            setLoadError({ linkIsDead: true, message: readPayerStrings().checkYouCopiedTheWholeLink })
            return
          }
          setLoadError({ linkIsDead: false, message: describePayerError(readError) })
        } else {
          setConnectionProblemMessage(describePayerError(readError))
        }
      }
      schedulePoll()
    }

    function schedulePoll() {
      window.clearTimeout(pollTimer)
      if (!isCurrent || document.hidden) return
      if (latestInvoice.current && !invoiceNeedsPolling(latestInvoice.current)) return
      pollTimer = window.setTimeout(loadInvoiceAndScheduleNextPoll, invoicePollIntervalMilliseconds)
    }

    function handleVisibilityChange() {
      if (document.hidden) window.clearTimeout(pollTimer)
      else if (!latestInvoice.current || invoiceNeedsPolling(latestInvoice.current)) void loadInvoiceAndScheduleNextPoll()
    }

    scheduleNextPoll.current = schedulePoll
    void loadInvoiceAndScheduleNextPoll()
    document.addEventListener("visibilitychange", handleVisibilityChange)
    return () => {
      isCurrent = false
      window.clearTimeout(pollTimer)
      document.removeEventListener("visibilitychange", handleVisibilityChange)
    }
  }, [invoiceId, applyInvoice])

  const applyInvoiceAndResumePolling = useCallback(
    (nextInvoice: PublicInvoice) => {
      newestShownReadNumber.current = newestReadNumber.current
      applyInvoice(nextInvoice)
      scheduleNextPoll.current()
    },
    [applyInvoice],
  )

  return { invoice, loadError, connectionProblemMessage, applyInvoiceAndResumePolling }
}
