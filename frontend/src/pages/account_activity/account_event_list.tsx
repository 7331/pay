// `/activity`'s "Updates" tab: the live events of the stream and the history (`GET /api/v1/events`) in one list.
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import type { PagedList } from "@/hooks/use_paged_list"
import type { AccountEvent } from "@/lib/api_types"
import { cn } from "@/lib/class_names"
import { formatShortTime } from "@/lib/time_formatting"
import { accountEventTitles, accountEventTones, describeAccountEventLine, type AccountEventTone } from "@/pages/account_activity/invoice_descriptions"
import { LoadOlderButton } from "@/pages/account_activity/load_older_button"

const toneDotClassNames: Record<AccountEventTone, string> = {
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-destructive",
  info: "bg-foreground/40",
}

// Each event once, newest first: the stream and a history page can both hold it. Ids are random (`evt_...`), so the
// order is the time each event was recorded, ties broken by id.
function mergeAccountEventsNewestFirst(...accountEventLists: AccountEvent[][]): AccountEvent[] {
  const accountEventById = new Map(accountEventLists.flat().map((accountEvent) => [accountEvent.id, accountEvent]))
  return [...accountEventById.values()].sort(
    (first, second) => new Date(second.created_at).getTime() - new Date(first.created_at).getTime() || second.id.localeCompare(first.id),
  )
}

export function AccountEventList({
  liveEvents,
  eventHistory,
  eventsCaughtUp,
  onOpenAccountEvent,
}: {
  liveEvents: AccountEvent[]
  eventHistory: PagedList<AccountEvent>
  eventsCaughtUp: boolean
  onOpenAccountEvent(accountEvent: AccountEvent): void
}) {
  const accountEvents = mergeAccountEventsNewestFirst(liveEvents, eventHistory.rows ?? [])
  // The live events show even when the history's first page failed; "Load older" then tries that page again.
  const historyFailed = eventHistory.rows === null && eventHistory.loadError !== ""
  return (
    <>
      {accountEvents.length === 0 ? (
        <Empty>
          <EmptyHeader>
            <EmptyTitle>{eventsCaughtUp ? "Quiet so far" : "Connecting…"}</EmptyTitle>
          </EmptyHeader>
        </Empty>
      ) : (
        <ItemGroup id="event_list" className="gap-0 rounded-2xl border">
          {accountEvents.map((accountEvent) => (
            <Item key={accountEvent.id} asChild size="sm" className="min-h-14 rounded-none border-b-border last:border-b-transparent">
              <button type="button" onClick={() => onOpenAccountEvent(accountEvent)} className="w-full text-left">
                <span aria-hidden="true" className={cn("size-2 shrink-0 rounded-full", toneDotClassNames[accountEventTones[accountEvent.type] ?? "info"])} />
                <ItemContent className="min-w-0">
                  <ItemTitle>{accountEventTitles[accountEvent.type] ?? accountEvent.type}</ItemTitle>
                  <ItemDescription className="truncate">{describeAccountEventLine(accountEvent)}</ItemDescription>
                </ItemContent>
                <span className="shrink-0 text-xs text-muted-foreground">{formatShortTime(accountEvent.created_at)}</span>
              </button>
            </Item>
          ))}
        </ItemGroup>
      )}
      <LoadOlderButton
        id="load_older_events_button"
        list={historyFailed ? { ...eventHistory, hasOlderRows: true, olderRowsLoadError: eventHistory.loadError } : eventHistory}
      />
    </>
  )
}
