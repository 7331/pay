// One of the account's schedules in a drawer (2026-10-21, PLAN.md section 18): how often and what's next,
// the invoices it made (`GET /api/v1/schedules/{id}/invoices`), pause or resume (`POST .../pause`,
// `.../resume`: resuming never bills a period that started while paused) and "Cancel schedule" after a confirm
// (`POST .../cancel`): no new invoice after that, those made run their course.
import { Ban, Pause, Play } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { describeError, fetchApiJson } from "@/lib/api_client"
import type { AccountSchedule } from "@/lib/api_types"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { formatShortTime } from "@/lib/time_formatting"
import { cn } from "@/lib/class_names"
import { DrawerInvoiceList } from "@/pages/account_activity/drawer_invoice_list"
import { describeInvoiceLine } from "@/pages/account_activity/invoice_descriptions"
import {
  describeScheduleAmount,
  describeScheduleFailure,
  describeScheduleTiming,
} from "@/pages/account_activity/schedule_descriptions"
import { ScheduleStatusBadge } from "@/pages/account_activity/schedule_status_badge"

type ScheduleAction = "pause" | "resume" | "cancel"

const actionDoneTexts: Record<ScheduleAction, string> = {
  pause: "Schedule paused.",
  resume: "Schedule back on.",
  cancel: "Schedule cancelled.",
}

export function ScheduleDrawer({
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
                <DrawerTitle className="text-3xl font-semibold tracking-tight tabular-nums">{describeScheduleAmount(schedule)}</DrawerTitle>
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
              loadErrorLead="Can't load its invoices"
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
                <AlertDialog>
                  <AlertDialogTrigger asChild>
                    <Button
                      id="cancel_schedule_button"
                      variant="destructive"
                      className={cn(touchTargetButtonClassName, "w-full justify-start")}
                      disabled={runningAction !== null}
                    >
                      {runningAction === "cancel" ? <Spinner /> : <Ban />} Cancel schedule
                    </Button>
                  </AlertDialogTrigger>
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>Cancel this {describeScheduleAmount(schedule)} schedule?</AlertDialogTitle>
                      <AlertDialogDescription>
                        No new invoice after this. Invoices already made can still be paid. This can't be undone.
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    <AlertDialogFooter>
                      <AlertDialogCancel className={touchTargetButtonClassName}>Keep it</AlertDialogCancel>
                      <AlertDialogAction
                        id="confirm_cancel_schedule_button"
                        variant="destructive"
                        className={touchTargetButtonClassName}
                        onClick={() => void runScheduleAction(schedule, "cancel")}
                      >
                        Cancel schedule
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              </div>
            ) : null}
          </div>
        ) : null}
      </DrawerContent>
    </Drawer>
  )
}
