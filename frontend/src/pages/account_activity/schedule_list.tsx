// "Repeating invoices" under `/activity`'s "Links" tab: the account's schedules (loaded by the page), each row "Monthly ·
// next Nov 20 · 3 made", and a drawer per schedule with its invoices, pause or resume, and cancel.
import { Ban, ChevronRight, Pause, Play } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/confirm_dialog"
import { Button } from "@/components/ui/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import type { PagedList } from "@/hooks/use_paged_list"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountSchedule, ScheduleInterval, ScheduleStatus } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { formatPrice } from "@/lib/invoice_price"
import { formatShortTime } from "@/lib/time_formatting"
import { DrawerInvoiceList, OpenableRowCard, PagedListView, RowBadge } from "@/pages/account_activity/account_list_parts"
import { describeInvoiceLine } from "@/pages/account_activity/invoice_descriptions"

export function AccountScheduleList({ scheduleList, liveReloadCount }: { scheduleList: PagedList<AccountSchedule>; liveReloadCount: number }) {
  const [openedScheduleId, setOpenedScheduleId] = useState<string | null>(null)
  const openedSchedule = scheduleList.rows?.find((schedule) => schedule.id === openedScheduleId) ?? null

  return (
    <>
      <PagedListView
        list={scheduleList}
        name="schedules"
        loadOlderButtonId="load_older_schedules_button"
        emptyContent={
          <p className="px-1 py-2 text-sm text-muted-foreground">None yet. In New, Options, set "Repeat" to daily, weekly or monthly.</p>
        }
      >
        {(shownRows) => (
          <ItemGroup id="schedule_list" className="gap-2">
            {shownRows.map((schedule) => (
              <OpenableRowCard key={schedule.id} testId="schedule_row" onOpen={() => setOpenedScheduleId(schedule.id)}>
                <ItemContent className="min-w-0">
                  <ItemTitle className="tabular-nums">{formatPrice(schedule.price)}</ItemTitle>
                  <ItemDescription className="truncate">
                    {[describeScheduleTiming(schedule), schedule.note].filter(Boolean).join(" · ")}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  <ScheduleStatusBadge scheduleStatus={schedule.status} />
                  <ChevronRight className="size-4 text-muted-foreground" />
                </ItemActions>
              </OpenableRowCard>
            ))}
          </ItemGroup>
        )}
      </PagedListView>
      <ScheduleDrawer
        schedule={openedSchedule}
        reloadCount={liveReloadCount}
        onClose={() => setOpenedScheduleId(null)}
        onScheduleChange={(nextSchedule) => scheduleList.changeRow(nextSchedule.id, () => nextSchedule)}
      />
    </>
  )
}

// One of the account's schedules in a drawer: how often and what's next, the invoices it made, pause or resume (resuming
// never bills a period that started while paused) and "Cancel schedule" after a confirm: no new invoice after that, those
// made run their course.
type ScheduleAction = "pause" | "resume" | "cancel"

const actionDoneTexts: Record<ScheduleAction, string> = {
  pause: "Schedule paused.",
  resume: "Schedule back on.",
  cancel: "Schedule cancelled.",
}

function ScheduleDrawer({
  schedule,
  reloadCount,
  onClose,
  onScheduleChange,
}: {
  schedule: AccountSchedule | null
  // Changes when an account event arrives, so the open drawer's invoices follow.
  reloadCount: number
  onClose(): void
  onScheduleChange(nextSchedule: AccountSchedule): void
}) {
  const [runningAction, setRunningAction] = useState<ScheduleAction | null>(null)
  async function runScheduleAction(scheduleToChange: AccountSchedule, action: ScheduleAction) {
    setRunningAction(action)
    try {
      const changedSchedule = await fetchApiJson<AccountSchedule>(
        `/api/v1/schedules/${encodeURIComponent(scheduleToChange.id)}/${action}`,
        { method: "POST" },
      )
      onScheduleChange(changedSchedule)
      toast.success(actionDoneTexts[action])
    } catch (actionError) {
      toast.error(describeError(actionError))
    } finally {
      setRunningAction(null)
    }
  }

  const scheduleIsLive = schedule?.status === "active" || schedule?.status === "paused"

  return (
    <Drawer open={schedule !== null} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DrawerContent className="sm:mx-auto sm:max-w-[440px]">
        {schedule ? (
          <div className="mx-auto w-full max-w-[440px] overflow-y-auto px-5 pb-6">
            <DrawerHeader className="items-start px-0 pt-5 text-left md:text-left">
              <div className="flex w-full items-center justify-between gap-3">
                <DrawerTitle className="text-3xl font-semibold tracking-tight tabular-nums">{formatPrice(schedule.price)}</DrawerTitle>
                <ScheduleStatusBadge scheduleStatus={schedule.status} />
              </div>
              <DrawerDescription className="text-[15px]">{schedule.note || "No note"}</DrawerDescription>
            </DrawerHeader>
            <p id="schedule_drawer_timing" className="text-[15px] font-medium tabular-nums">
              {describeScheduleTiming(schedule)}
            </p>
            {schedule.status === "active" && schedule.last_failure_code ? (
              <p className="mt-2 text-sm text-warning">{describeScheduleFailure(schedule)}</p>
            ) : null}
            <p className="mt-2 text-sm text-muted-foreground">
              Each invoice goes to your webhook and API as <span className="font-mono">schedule.invoice_created</span>; send its link to your payer.
            </p>
            <Separator className="my-4" />
            <h2 className="mb-2 px-1 text-sm font-medium text-muted-foreground">Invoices</h2>
            <DrawerInvoiceList
              key={schedule.id}
              listId="schedule_invoice_list"
              invoicesPath={`/api/v1/schedules/${encodeURIComponent(schedule.id)}/invoices`}
              reloadCount={reloadCount}
              emptyText="None yet."
              listName="its invoices"
              describeRow={(scheduledInvoice) => ({
                title: formatShortTime(scheduledInvoice.schedule_period_start ?? scheduledInvoice.created_at),
                line: describeInvoiceLine({ ...scheduledInvoice, note: "" }) || (scheduledInvoice.order_id ?? ""),
              })}
            />
            {scheduleIsLive ? (
              <div className="mt-4 flex flex-col gap-2">
                {schedule.status === "active" ? (
                  <Button
                    id="pause_schedule_button"
                    variant="secondary"
                    className={cn(touchTargetButtonClassName, "w-full justify-start")}
                    disabled={runningAction !== null}
                    onClick={() => void runScheduleAction(schedule, "pause")}
                  >
                    {runningAction === "pause" ? <Spinner /> : <Pause />} Pause
                  </Button>
                ) : (
                  <Button
                    id="resume_schedule_button"
                    variant="secondary"
                    className={cn(touchTargetButtonClassName, "w-full justify-start")}
                    disabled={runningAction !== null}
                    onClick={() => void runScheduleAction(schedule, "resume")}
                  >
                    {runningAction === "resume" ? <Spinner /> : <Play />} Resume
                  </Button>
                )}
                <ConfirmDialog
                  trigger={
                    <Button id="cancel_schedule_button" variant="destructive" className={cn(touchTargetButtonClassName, "w-full justify-start")} disabled={runningAction !== null}>
                      {runningAction === "cancel" ? <Spinner /> : <Ban />} Cancel schedule
                    </Button>
                  }
                  title={`Cancel this ${formatPrice(schedule.price)} schedule?`}
                  description="No new invoice after this. Invoices already made can still be paid. This can't be undone."
                  confirmContent="Cancel schedule"
                  confirmButtonId="confirm_cancel_schedule_button"
                  onConfirm={() => void runScheduleAction(schedule, "cancel")}
                />
              </div>
            ) : null}
          </div>
        ) : null}
      </DrawerContent>
    </Drawer>
  )
}

const scheduleIntervalLabels: Record<ScheduleInterval, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
}

// "Monthly · next Nov 20", "Weekly · 3 of 12 made", "Daily · paused"; the end reached reads "12 made".
function describeScheduleTiming(schedule: AccountSchedule): string {
  const intervalText = scheduleIntervalLabels[schedule.interval]
  const madeText =
    schedule.ends_after_invoice_count === null
      ? `${schedule.created_invoice_count} made`
      : `${schedule.created_invoice_count} of ${schedule.ends_after_invoice_count} made`
  const nextText = schedule.status === "active" && schedule.next_period_start ? `next ${formatShortTime(schedule.next_period_start)}` : ""
  return [intervalText, nextText, madeText].filter(Boolean).join(" · ")
}

// Why the last try made no invoice, in words; the watcher tries again on its own.
function describeScheduleFailure(schedule: AccountSchedule): string {
  if (!schedule.last_failure_code) return ""
  if (schedule.last_failure_code === "price_unavailable") return "The last invoice waits for prices to come back. It's retried on its own."
  if (schedule.last_failure_code === "order_id_taken") return "Another invoice already has this period's order id, so none was made for it."
  if (schedule.last_failure_code === "period_already_billed") return "This period's invoice was already made, so the try was skipped."
  return `The last invoice couldn't be made (${schedule.last_failure_code.replaceAll("_", " ")}). It's retried on its own.`
}

const statusLabels: Record<ScheduleStatus, string> = {
  active: "On",
  paused: "Paused",
  cancelled: "Cancelled",
  completed: "Done",
}

const statusClassNames: Partial<Record<ScheduleStatus, string>> = {
  active: "bg-success/15 text-success",
  paused: "bg-warning/15 text-warning",
}

function ScheduleStatusBadge({ scheduleStatus }: { scheduleStatus: ScheduleStatus }) {
  return <RowBadge className={statusClassNames[scheduleStatus]}>{statusLabels[scheduleStatus] ?? scheduleStatus}</RowBadge>
}
