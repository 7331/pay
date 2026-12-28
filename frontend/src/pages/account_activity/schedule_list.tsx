// "Repeating invoices" under `/activity`'s "Links" tab: the account's schedules (loaded by the page), each row "Monthly ·
// next Nov 20 · 3 made", and a drawer per schedule with its invoices, pause or resume, and cancel.
import { ChevronRight } from "lucide-react"
import { useState } from "react"

import { ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import type { PagedList } from "@/hooks/use_paged_list"
import type { AccountSchedule } from "@/lib/api_types"
import { OpenableRowCard, PagedListView } from "@/pages/account_activity/paged_list_view"
import { describeScheduleAmount, describeScheduleTiming } from "@/pages/account_activity/schedule_descriptions"
import { ScheduleDrawer } from "@/pages/account_activity/schedule_drawer"
import { ScheduleStatusBadge } from "@/pages/account_activity/schedule_status_badge"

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
                  <ItemTitle className="tabular-nums">{describeScheduleAmount(schedule)}</ItemTitle>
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
