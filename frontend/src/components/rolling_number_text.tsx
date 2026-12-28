// A shown amount that rolls only when it changes, never up from zero on arrival, and always lands on
// `formatDisplayText(decimalText)` exactly: the in-between frames are display only (a float, never money math). A Motion
// value as the child of a motion element skips React renders (https://motion.dev/docs/react-animation). Give the
// wrapper `tabular-nums` so the digits keep their width while they roll.
import { animate, motion, useMotionValue, useReducedMotion } from "motion/react"
import { useEffect, useRef } from "react"

import { countDecimalPlaces } from "@/lib/amount_formatting"
import { numberCountDurationSeconds, numberCountEase } from "@/lib/motion_presets"

export function RollingNumberText({
  decimalText,
  formatDisplayText,
  className,
}: {
  decimalText: string
  // Turns a plain decimal string ("12.5") into what the page shows ("12.50", "$12.50"); must accept any decimal.
  formatDisplayText(decimalText: string): string
  className?: string
}) {
  const prefersReducedMotion = useReducedMotion()
  const finalDisplayText = formatDisplayText(decimalText)
  const shownText = useMotionValue(finalDisplayText)
  // The number on screen right now, so a change mid-roll continues from where the digits are; null until mounted.
  const shownNumber = useRef<number | null>(null)
  // The latest formatter without restarting the roll on every parent render (the payer page renders every second).
  const latestFormatDisplayText = useRef(formatDisplayText)
  useEffect(() => {
    latestFormatDisplayText.current = formatDisplayText
  })

  useEffect(() => {
    const targetNumber = Number(decimalText)
    const fromNumber = shownNumber.current
    if (prefersReducedMotion || fromNumber === null || fromNumber === targetNumber) {
      shownNumber.current = targetNumber
      shownText.set(finalDisplayText)
      return
    }
    const fractionDigits = countDecimalPlaces(decimalText)
    const runningRoll = animate(fromNumber, targetNumber, {
      duration: numberCountDurationSeconds,
      ease: numberCountEase,
      onUpdate: (frameNumber) => {
        shownNumber.current = frameNumber
        shownText.set(latestFormatDisplayText.current(frameNumber.toFixed(fractionDigits)))
      },
      onComplete: () => {
        shownNumber.current = targetNumber
        shownText.set(finalDisplayText)
      },
    })
    return () => runningRoll.stop()
  }, [decimalText, finalDisplayText, prefersReducedMotion, shownText])

  return <motion.span className={className}>{shownText}</motion.span>
}
