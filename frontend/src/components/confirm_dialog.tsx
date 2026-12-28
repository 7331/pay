// The question before a step that can't be taken back: the trigger opens it, and only its action button runs the step.
import type { ReactElement, ReactNode } from "react"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { touchTargetButtonClassName } from "@/lib/button_size_class_names"

export function ConfirmDialog({
  trigger,
  title,
  description,
  cancelText = "Keep it",
  confirmContent,
  confirmVariant = "destructive",
  confirmButtonId,
  confirmButtonTestId,
  onConfirm,
}: {
  trigger: ReactElement
  title: string
  description: string
  cancelText?: string
  confirmContent: ReactNode
  confirmVariant?: "default" | "destructive"
  confirmButtonId?: string
  // For a dialog of which a list shows one per row.
  confirmButtonTestId?: string
  onConfirm(): void
}) {
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>{trigger}</AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel className={touchTargetButtonClassName}>{cancelText}</AlertDialogCancel>
          <AlertDialogAction id={confirmButtonId} data-testid={confirmButtonTestId} variant={confirmVariant} className={touchTargetButtonClassName} onClick={onConfirm}>
            {confirmContent}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
