import type { AccountSchedule, ScheduleInterval } from "@/lib/api_types"
import { formatPrice } from "@/lib/invoice_price"
import { formatShortTime } from "@/lib/time_formatting"

const scheduleIntervalLabels: Record<ScheduleInterval, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
}

export function describeScheduleAmount(schedule: AccountSchedule): string {
  return formatPrice(schedule.price) ?? schedule.price.currency
}

// "Monthly · next Nov 20", "Weekly · 3 of 12 made", "Daily · paused"; the end reached reads "12 made".
export function describeScheduleTiming(schedule: AccountSchedule): string {
  const intervalText = scheduleIntervalLabels[schedule.interval] ?? schedule.interval
  const madeText =
    schedule.ends_after_invoice_count === null
      ? `${schedule.created_invoice_count} made`
      : `${schedule.created_invoice_count} of ${schedule.ends_after_invoice_count} made`
  const nextText = schedule.status === "active" && schedule.next_period_start ? `next ${formatShortTime(schedule.next_period_start)}` : ""
  return [intervalText, nextText, madeText].filter(Boolean).join(" · ")
}

// Why the last try made no invoice, in words; the watcher tries again on its own.
export function describeScheduleFailure(schedule: AccountSchedule): string {
  if (!schedule.last_failure_code) return ""
  if (schedule.last_failure_code === "price_unavailable") return "The last invoice waits for prices to come back. It's retried on its own."
  if (schedule.last_failure_code === "order_id_taken") return "Another invoice already has this period's order id, so none was made for it."
  if (schedule.last_failure_code === "period_already_billed") return "This period's invoice was already made, so the try was skipped."
  return `The last invoice couldn't be made (${schedule.last_failure_code.replaceAll("_", " ")}). It's retried on its own.`
}
