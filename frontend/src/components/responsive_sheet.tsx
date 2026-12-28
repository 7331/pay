// A Drawer on a phone, a Dialog from 768 px (shadcn's responsive pattern, https://ui.shadcn.com/docs/components/drawer).
// Without a description the content drops `aria-describedby`, as Radix asks
// (https://www.radix-ui.com/primitives/docs/components/dialog#description). No sheet is ever wider than the screen: the
// Drawer's scroll area is `min-w-0`, so a wide child (an iOS date field, temporal_input.tsx) shrinks instead.
import type { ReactNode } from "react"

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerNestedRoot, DrawerTitle } from "@/components/ui/drawer"
import { useScreenIsWide } from "@/hooks/use_media_query"
import { cn } from "@/lib/class_names"

export function ResponsiveSheet({
  isOpen,
  onOpenChange,
  title,
  titleClassName,
  titleAside,
  description,
  dialogClassName,
  sheetId,
  testId,
  isNested = false,
  children,
}: {
  isOpen: boolean
  onOpenChange: (nextIsOpen: boolean) => void
  title: string
  titleClassName?: string
  // At the end of the title's line, like an invoice's status.
  titleAside?: ReactNode
  description?: ReactNode
  // Where a wide screen's padding differs from the other sheets'.
  dialogClassName?: string
  // The id and test id on the sheet's content, for the e2e.
  sheetId?: string
  testId?: string
  // Opened from inside another sheet (a Monero chain's wallet from the "Coins and networks" sheet): on a phone a nested
  // Drawer, which must be rendered within its parent Drawer; a Dialog stacks over the other by itself.
  isNested?: boolean
  children: ReactNode
}) {
  const screenIsWide = useScreenIsWide()
  const describedByProps = description ? {} : { "aria-describedby": undefined }
  const fullTitleClassName = cn("text-2xl font-semibold tracking-tight", titleClassName)
  const withTitleAside = (titleElement: ReactNode) =>
    titleAside ? (
      <div className="flex w-full items-center justify-between gap-3">
        {titleElement}
        {titleAside}
      </div>
    ) : (
      titleElement
    )
  if (screenIsWide) {
    return (
      <Dialog open={isOpen} onOpenChange={onOpenChange}>
        <DialogContent id={sheetId} data-testid={testId} {...describedByProps} className={cn("max-h-[90dvh] gap-0 overflow-y-auto rounded-3xl p-7 sm:max-w-[440px]", dialogClassName)}>
          <DialogHeader className="pb-4 text-left">
            {withTitleAside(<DialogTitle className={fullTitleClassName}>{title}</DialogTitle>)}
            {description ? <DialogDescription className="text-[15px]">{description}</DialogDescription> : null}
          </DialogHeader>
          {children}
        </DialogContent>
      </Dialog>
    )
  }
  const DrawerRoot = isNested ? DrawerNestedRoot : Drawer
  return (
    <DrawerRoot open={isOpen} onOpenChange={onOpenChange}>
      <DrawerContent id={sheetId} data-testid={testId} {...describedByProps}>
        <div className="mx-auto w-full max-w-[440px] min-w-0 overflow-x-hidden overflow-y-auto px-5 pb-[max(env(safe-area-inset-bottom),1.25rem)]">
          {/* The drawer centers its header's text; beside a title with an aside the description starts at the left. */}
          <DrawerHeader className={cn("px-0 pt-5 pb-4 text-left md:text-left", titleAside && "items-start")}>
            {withTitleAside(<DrawerTitle className={fullTitleClassName}>{title}</DrawerTitle>)}
            {description ? <DrawerDescription className="text-[15px]">{description}</DrawerDescription> : null}
          </DrawerHeader>
          {children}
        </div>
      </DrawerContent>
    </DrawerRoot>
  )
}
