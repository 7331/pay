import { useEffect, useState } from "react"

import { useCurrentTimeEverySecond } from "@/hooks/use_current_time_every_second"
import { formatFiatAmount } from "@/lib/amount_formatting"
import { fetchApiJson } from "@/lib/api_client"
import type { AccountInvoicePage } from "@/lib/api_types"

const paidStatuses = new Set(["paid", "overpaid"])
// The most rows the API answers at once.
const largestPageSize = 200

async function readPaidUsdSince(paidFrom: Date): Promise<string> {
  let totalCents = 0
  let cursor: string | null = null
  do {
    const query = new URLSearchParams({ paid_from: paidFrom.toISOString(), limit: String(largestPageSize) })
    if (cursor !== null) query.set("cursor", cursor)
    const page: AccountInvoicePage = await fetchApiJson<AccountInvoicePage>(`/api/v1/invoices?${query}`)
    for (const invoice of page.items) {
      if (paidStatuses.has(invoice.status) && invoice.estimated_value.usd !== null) totalCents += Math.round(Number(invoice.estimated_value.usd) * 100)
    }
    cursor = page.next_cursor
  } while (cursor !== null)
  return formatFiatAmount((totalCents / 100).toFixed(2), "USD")
}

// What was paid since midnight here, whenever the invoices were made. Read again with `reloadCount` and when a new day
// starts; a failed read keeps the last total, and says so when there is none.
export function PaidTodayTotal({ reloadCount }: { reloadCount: number }) {
  const [paidTodayText, setPaidTodayText] = useState("…")
  const midnightMilliseconds = new Date(useCurrentTimeEverySecond()).setHours(0, 0, 0, 0)
  useEffect(() => {
    let isCurrent = true
    readPaidUsdSince(new Date(midnightMilliseconds)).then(
      (nextPaidTodayText) => {
        if (isCurrent) setPaidTodayText(nextPaidTodayText)
      },
      (readError: unknown) => {
        console.warn("Today's total could not be read.", readError)
        if (isCurrent) setPaidTodayText((currentText) => (currentText === "…" ? "can't load" : currentText))
      },
    )
    return () => {
      isCurrent = false
    }
  }, [midnightMilliseconds, reloadCount])
  return (
    <p className="text-[15px] text-muted-foreground">
      Paid today{" "}
      <span data-testid="paid_today_total" className="font-semibold text-foreground tabular-nums">
        {paidTodayText}
      </span>
    </p>
  )
}
