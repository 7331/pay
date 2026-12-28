// "Repeating invoices" under `/activity`'s "Links" tab: the account's schedules (loaded by the page), each row "Monthly ·
// next Nov 20 · 3 made", and a drawer per schedule with its invoices, pause or resume, and cancel.
import { ChevronRight } from "lucide-react"
import { useState } from "react"

import { LoadProblem } from "@/components/load_problem"
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import type { PagedList } from "@/hooks/use_paged_list"
import type { AccountSchedule } from "@/lib/api_types"
import { LoadOlderButton } from "@/pages/account_activity/load_older_button"
import { describeScheduleAmount, describeScheduleTiming } from "@/pages/account_activity/schedule_descriptions"
import { ScheduleDrawer } from "@/pages/account_activity/schedule_drawer"
import { ScheduleStatusBadge } from "@/pages/account_activity/schedule_status_badge"

export function AccountScheduleList({ scheduleList, liveReloadCount }: { scheduleList: PagedList<AccountSchedule>; liveReloadCount: number }) {
  const { rows: schedules } = scheduleList
  const [openedScheduleId, setOpenedScheduleId] = useState<string | null>(null)
  const openedSchedule = schedules?.find((schedule) => schedule.id === openedScheduleId) ?? null

  return (
    <>
      <LoadProblem name="schedules" loadError={scheduleList.loadError} neverLoaded={scheduleList.rows === null} onRetry={scheduleList.reloadShownRows} />
      {schedules === null && !scheduleList.loadError ? (
        <div className="flex flex-col gap-2">
          {[0, 1].map((placeholderIndex) => (
            <Skeleton key={placeholderIndex} className="h-16 w-full rounded-2xl" />
          ))}
        </div>
      ) : schedules === null ? null : schedules.length === 0 ? (
        <p className="px-1 py-2 text-sm text-muted-foreground">None yet. In New, Options, set "Repeat" to daily, weekly or monthly.</p>
      ) : (
        <ItemGroup id="schedule_list" className="gap-2">
          {schedules.map((schedule) => (
            <Item key={schedule.id} asChild variant="outline" className="min-h-16 rounded-2xl">
              <button type="button" data-testid="schedule_row" onClick={() => setOpenedScheduleId(schedule.id)} className="w-full text-left">
                <ItemContent className="min-w-0">
                  <ItemTitle className="tabular-nums">{describeScheduleAmount(schedule)}</ItemTitle>
                  <ItemDescription className="truncate">
                    {[describeScheduleTiming(schedule), schedule.note].filter(Boolean).join(" · ")}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  <ScheduleStatusBadge scheduleStatus={schedule.status} />
                  <ChevronRight className="size-4 text-muted-foreground" />
                </ItemActions>
              </button>
            </Item>
          ))}
        </ItemGroup>
      )}
      <LoadOlderButton id="load_older_schedules_button" list={scheduleList} />
      <ScheduleDrawer
        schedule={openedSchedule}
        reloadCount={liveReloadCount}
        onClose={() => setOpenedScheduleId(null)}
        onScheduleChange={(nextSchedule) => scheduleList.changeRow(nextSchedule.id, () => nextSchedule)}
      />
    </>
  )
}
