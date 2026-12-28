// Above or in place of what a read brings: the skeleton while the first read is on its way, and "Try again" when a read
// failed. What an earlier read brought stays under it.
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"

export function LoadState({
  name,
  loadError,
  neverLoaded,
  skeleton = null,
  onRetry,
}: {
  // "invoices", "your passkeys": what "Can't load …" ends on.
  name: string
  loadError: string
  neverLoaded: boolean
  skeleton?: ReactNode
  onRetry(): void
}) {
  if (!loadError) return neverLoaded ? skeleton : null
  return (
    <div data-testid="load_problem" role="alert" className="flex flex-col items-center gap-1 py-3 text-center text-sm text-destructive">
      <p>
        Can't {neverLoaded ? "load" : "refresh"} {name}: {loadError}
      </p>
      <Button type="button" variant="ghost" className={touchTargetButtonClassName} onClick={onRetry}>
        Try again
      </Button>
    </div>
  )
}
