// The success mark: a green disc that pops in with a soft halo and a check that draws itself (Motion; reduced motion
// shows the end state).
import { motion, useReducedMotion } from "motion/react"
import type { ReactNode } from "react"

import { cn } from "@/lib/class_names"

export function SuccessCheckMark({ sizeClassName = "size-20", tone = "success" }: { sizeClassName?: string; tone?: "success" | "muted" }) {
  const prefersReducedMotion = useReducedMotion()
  return (
    <div className={cn("relative grid place-items-center", sizeClassName)} aria-hidden="true">
      <motion.span
        className={cn("absolute inset-0 rounded-full", tone === "success" ? "bg-success/30" : "bg-muted")}
        initial={prefersReducedMotion ? { opacity: 0 } : { opacity: 0.6, scale: 1 }}
        animate={{ opacity: 0, scale: 1.8 }}
        transition={{ duration: 0.9, delay: 0.2, ease: "easeOut" }}
      />
      <motion.span
        className={cn(
          "absolute inset-0 grid place-items-center rounded-full",
          tone === "success" ? "bg-success text-success-foreground" : "bg-muted text-muted-foreground",
        )}
        initial={prefersReducedMotion ? false : { scale: 0.4, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        transition={{ type: "spring", visualDuration: 0.4, bounce: 0.3 }}
      >
        <svg viewBox="0 0 24 24" className="size-1/2" fill="none" stroke="currentColor" strokeWidth={2.8} strokeLinecap="round" strokeLinejoin="round">
          <DrawnCheckPath delaySeconds={0.2} durationSeconds={0.45} />
        </svg>
      </motion.span>
    </div>
  )
}

// A check mark stroke that draws itself (Motion's pathLength, https://motion.dev/docs/react-svg-animation). Reduced
// motion shows it drawn: MotionConfig's reducedMotion="user" stops transforms only, so the draw is skipped here.
export function DrawnCheckPath({ delaySeconds = 0.05, durationSeconds = 0.3 }: { delaySeconds?: number; durationSeconds?: number }) {
  const prefersReducedMotion = useReducedMotion()
  return (
    <motion.path
      d="M5 12.5l4.5 4.5L19 7.5"
      initial={prefersReducedMotion ? false : { pathLength: 0 }}
      animate={{ pathLength: 1 }}
      transition={{ duration: durationSeconds, delay: delaySeconds, ease: "easeOut" }}
    />
  )
}

// The calm "Confirming" ring: an arc that eases most of the way round while the block is not final yet; the center holds
// whatever the screen puts there. The finished state is the paid screen's check, so the arc never claims 100%. A Monero
// invoice counts its confirmations, so its screen passes how far round the arc stands; the others wait for `finalized`
// (seconds on Polygon) with the arc settled at 0.72.
export function ConfirmingProgressRing({
  children,
  className,
  arcFraction = 0.72,
}: {
  children?: ReactNode
  className?: string
  // Below 1: the finished state is the paid screen's check.
  arcFraction?: number
}) {
  const prefersReducedMotion = useReducedMotion()
  return (
    <div className={cn("relative grid size-36 place-items-center", className)}>
      <svg viewBox="0 0 144 144" className="absolute inset-0 size-full -rotate-90" aria-hidden="true">
        <circle cx="72" cy="72" r="66" fill="none" strokeWidth="6" className="stroke-foreground/[0.07]" />
        <motion.circle
          cx="72"
          cy="72"
          r="66"
          fill="none"
          strokeWidth="6"
          strokeLinecap="round"
          className="stroke-foreground"
          initial={prefersReducedMotion ? false : { pathLength: 0.04 }}
          animate={{ pathLength: arcFraction }}
          transition={{ duration: 2.4, ease: [0.16, 1, 0.3, 1] }}
        />
      </svg>
      {prefersReducedMotion ? null : (
        <motion.span
          aria-hidden="true"
          className="absolute inset-3 rounded-full bg-foreground/[0.04]"
          animate={{ opacity: [0.4, 1, 0.4] }}
          transition={{ duration: 2.4, repeat: Infinity, ease: "easeInOut" }}
        />
      )}
      <div className="relative">{children}</div>
    </div>
  )
}
