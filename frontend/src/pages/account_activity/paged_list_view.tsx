// One of the account's lists: a skeleton until its first page answers, "Try again" when a read failed, the empty text,
// or its rows with "Load older" while there are more pages.
import { ChevronDown } from "lucide-react"
import type { ReactNode } from "react"

import { LoadState } from "@/components/load_state"
import { Button } from "@/components/ui/button"
import { Item } from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import type { PagedList } from "@/hooks/use_paged_list"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"

export function PagedListView<Row>({
  list,
  name,
  skeleton = <RowSkeletons rowCount={2} />,
  emptyContent,
  loadOlderButtonId,
  children,
}: {
  list: PagedList<Row>
  // What "Can't load …" ends on.
  name: string
  skeleton?: ReactNode
  emptyContent: ReactNode
  loadOlderButtonId: string
  children(rows: Row[]): ReactNode
}) {
  return (
    <>
      <LoadState name={name} loadError={list.loadError} neverLoaded={list.rows === null} skeleton={skeleton} onRetry={list.reloadShownRows} />
      {list.rows?.length === 0 ? emptyContent : null}
      {list.rows?.length ? children(list.rows) : null}
      <LoadOlderButton id={loadOlderButtonId} list={list} />
    </>
  )
}

export function RowSkeletons({ rowCount, className }: { rowCount: number; className?: string }) {
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {Array.from({ length: rowCount }, (_, rowIndex) => (
        <Skeleton key={rowIndex} className="h-16 w-full rounded-2xl" />
      ))}
    </div>
  )
}

// A bordered row that opens its drawer.
export function OpenableRowCard({ testId, onOpen, children }: { testId: string; onOpen(): void; children: ReactNode }) {
  return (
    <Item asChild variant="outline" className="min-h-16 rounded-2xl">
      <button type="button" data-testid={testId} onClick={onOpen} className="w-full text-left">
        {children}
      </button>
    </Item>
  )
}

// One full-width 44 px tap that reads the next page, the API's error under it. Nothing once every page is shown.
export function LoadOlderButton({
  id,
  list,
}: {
  id: string
  list: Pick<PagedList<unknown>, "hasOlderRows" | "olderRowsAreLoading" | "olderRowsLoadError" | "loadOlderRows">
}) {
  if (!list.hasOlderRows) return null
  return (
    <div className="mt-3 flex flex-col gap-2">
      <Button id={id} type="button" variant="outline" disabled={list.olderRowsAreLoading} className={cn(touchTargetButtonClassName, "w-full")} onClick={list.loadOlderRows}>
        {list.olderRowsAreLoading ? <Spinner /> : <ChevronDown />} Load older
      </Button>
      {list.olderRowsLoadError ? <p className="text-center text-sm text-destructive">Can't load older: {list.olderRowsLoadError}</p> : null}
    </div>
  )
}
