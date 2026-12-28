// What went wrong, in the destructive colour, by the button or list it is about. Nothing without a message.
import type { ReactNode } from "react"

import { Alert, AlertDescription } from "@/components/ui/alert"

export function ErrorAlert({ id, className, children }: { id?: string; className?: string; children: ReactNode }) {
  if (!children) return null
  return (
    <Alert id={id} variant="destructive" className={className}>
      <AlertDescription>{children}</AlertDescription>
    </Alert>
  )
}
