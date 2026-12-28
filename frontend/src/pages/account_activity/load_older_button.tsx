// "Load older" under a list that has more pages: one full-width 44 px tap that reads the next one, the API's refusal
// under it. Nothing once every page is shown.
import { ChevronDown } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import type { PagedList } from "@/hooks/use_paged_list"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"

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
