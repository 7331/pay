// The filled pill behind the picked option of a segmented row: render it inside the picked option only, with one
// `layoutId` per row, and Motion slides it from the old option to the new one
// (https://motion.dev/docs/react-layout-animations). The option and its label need `relative` so the text stays above
// it. The radius sits in `style`, where Motion keeps it undistorted while the pill stretches.
import { motion } from "motion/react"

import { settleSpring } from "@/lib/motion_presets"
import { cn } from "@/lib/class_names"

export function SlidingSelectionPill({
  layoutId,
  borderRadius = 10,
  className,
}: {
  layoutId: string
  borderRadius?: number
  className?: string
}) {
  return (
    <motion.span
      layoutId={layoutId}
      aria-hidden="true"
      transition={settleSpring}
      style={{ borderRadius }}
      className={cn("absolute inset-[3px] bg-foreground", className)}
    />
  )
}
