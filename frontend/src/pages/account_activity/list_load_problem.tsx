// A list that could not be read, with "Try again": in place of a list that never loaded, above one that did (its rows
// stay). Nothing while it reads fine.
import { Button } from "@/components/ui/button"
import type { PagedList } from "@/hooks/use_paged_list"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"

export function ListLoadProblem({ listName, list }: { listName: string; list: Pick<PagedList<unknown>, "rows" | "loadError" | "reloadShownRows"> }) {
  if (!list.loadError) return null
  return (
    <div data-testid="list_load_problem" role="alert" className="flex flex-col items-center gap-1 py-3 text-center text-sm text-destructive">
      <p>
        Can't {list.rows === null ? "load" : "refresh"} {listName}: {list.loadError}
      </p>
      <Button type="button" variant="ghost" className={touchTargetButtonClassName} onClick={list.reloadShownRows}>
        Try again
      </Button>
    </div>
  )
}
