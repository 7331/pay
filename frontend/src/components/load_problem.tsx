// Something that could not be read, with "Try again": in place of what never loaded, above what did (that stays).
// Nothing while it reads fine.
import { Button } from "@/components/ui/button"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"

export function LoadProblem({
  name,
  loadError,
  neverLoaded,
  onRetry,
}: {
  // "invoices", "your passkeys": what "Can't load …" ends on.
  name: string
  loadError: string
  neverLoaded: boolean
  onRetry(): void
}) {
  if (!loadError) return null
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
