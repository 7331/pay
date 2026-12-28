import { Badge } from "@/components/ui/badge"
import type { ScheduleStatus } from "@/lib/api_types"
import { cn } from "@/lib/class_names"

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

export function ScheduleStatusBadge({ scheduleStatus }: { scheduleStatus: ScheduleStatus }) {
  return (
    <Badge variant="secondary" className={cn("h-6 rounded-full px-2.5", statusClassNames[scheduleStatus])}>
      {statusLabels[scheduleStatus] ?? scheduleStatus}
    </Badge>
  )
}
