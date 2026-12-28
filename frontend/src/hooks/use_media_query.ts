// Whether a CSS media query matches now, kept current.
import { useCallback, useSyncExternalStore } from "react"

export function useMediaQuery(mediaQueryText: string): boolean {
  const subscribeToMediaQuery = useCallback(
    (onMediaQueryChange: () => void) => {
      const mediaQueryList = window.matchMedia(mediaQueryText)
      mediaQueryList.addEventListener("change", onMediaQueryChange)
      return () => mediaQueryList.removeEventListener("change", onMediaQueryChange)
    },
    [mediaQueryText],
  )
  return useSyncExternalStore(subscribeToMediaQuery, () => window.matchMedia(mediaQueryText).matches)
}

// From shadcn's `md` breakpoint on, a sheet is a Dialog, below it a Drawer (its responsive pattern,
// https://ui.shadcn.com/docs/components/drawer).
export function useScreenIsWide(): boolean {
  return useMediaQuery("(min-width: 768px)")
}
