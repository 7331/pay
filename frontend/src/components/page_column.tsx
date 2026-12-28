// The one layout every screen uses, an app shell: the document never scrolls, the top bar and `footer` stay put and only
// the content between them scrolls. The bars sit outside the scroller because iOS Safari ignores `overscroll-behavior`
// on a box with nothing to scroll (https://webkit.org/b/243452). On a short screen the whole column scrolls instead,
// since pinned bars would leave a sliver of content. Inside `PageContentRisesInContext` only the content and footer
// move on mount: the payer page swaps screens by remounting them, and the brand must not blink each time.
import { Plus, Rows3, Settings } from "lucide-react"
import { motion } from "motion/react"
import { type ReactNode, use, useEffect, useState } from "react"
import { Link, useLocation } from "react-router"

import { PageContentRisesInContext } from "@/components/page_content_rises_in_context"
import { SandboxBanner } from "@/components/sandbox_banner"
import { useAccountSession } from "@/hooks/use_account_session"
import { cn } from "@/lib/class_names"
import { settleSpring } from "@/lib/motion_presets"

const contentEntranceAnimation = { initial: { opacity: 0, y: 12 }, animate: { opacity: 1, y: 0 }, transition: settleSpring }

export function PageColumn({
  topBar,
  children,
  footer,
  className,
}: {
  topBar?: ReactNode
  children: ReactNode
  footer?: ReactNode
  className?: string
}) {
  const entranceAnimation = use(PageContentRisesInContext) ? contentEntranceAnimation : {}
  const accountTabBarIsShown = useAccountTabBarIsShown()
  const { setScroller, contentIsAboveView, contentIsBelowView } = useScrollEdgeVisibility()
  const columnEndsWithContent = !footer && !accountTabBarIsShown
  return (
    <div className="fixed inset-0 flex justify-center bg-background sm:items-center sm:bg-muted/50 sm:px-6 sm:py-12 short-screen:py-0">
      <main
        className={cn(
          "flex h-full w-full max-w-[440px] flex-col overflow-hidden bg-background",
          "sm:h-[min(820px,100%)] sm:rounded-[28px] sm:border sm:shadow-xl sm:shadow-black/5",
          "short-screen:overflow-y-auto short-screen:overscroll-contain",
          className,
        )}
      >
        <div
          className={cn(
            "shrink-0 border-b px-5 pt-[max(env(safe-area-inset-top),0.75rem)] transition-colors sm:px-7",
            contentIsAboveView ? "border-border" : "border-transparent",
          )}
        >
          <SandboxBanner className="mb-1" />
          {topBar}
        </div>
        {/* Focusable so the keyboard can scroll text below the last control (Safari makes no scroller focusable). */}
        <div
          ref={setScroller}
          id="page_column_content"
          tabIndex={0}
          className={cn(
            "flex min-h-0 flex-1 flex-col overflow-x-hidden overflow-y-auto overscroll-contain px-5 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:ring-inset sm:px-7",
            "short-screen:flex-none short-screen:overflow-visible",
            columnEndsWithContent ? "pb-[max(env(safe-area-inset-bottom),1.25rem)] sm:pb-7" : "pb-3",
          )}
        >
          <motion.div className="flex flex-1 flex-col" {...entranceAnimation}>
            {children}
          </motion.div>
        </div>
        {footer ? (
          <motion.div
            {...entranceAnimation}
            className={cn(
              "flex shrink-0 flex-col gap-2 border-t px-5 pt-3 transition-colors sm:px-7",
              contentIsBelowView ? "border-border" : "border-transparent",
              accountTabBarIsShown ? "pb-3" : "pb-[max(env(safe-area-inset-bottom),1.25rem)] sm:pb-7",
            )}
          >
            {footer}
          </motion.div>
        ) : null}
        {accountTabBarIsShown ? (
          <div className="shrink-0 border-t pb-[max(env(safe-area-inset-bottom),0.375rem)] sm:pb-2">
            <AccountTabBar />
          </div>
        ) : null}
      </main>
    </div>
  )
}

// The signed-in account's bottom tab bar: New (`/`), Activity and Settings, each a lucide icon over
// a short label, at least 44 px tall, the current one marked with `aria-current="page"` and a pill that slides between
// tabs (https://motion.dev/docs/react-layout-animations). PageColumn puts it at the bottom of the column, over the
// phone's safe-area inset.
const accountTabs = [
  { path: "/", id: "account_tab_new", label: "New", icon: Plus },
  { path: "/activity", id: "account_tab_activity", label: "Activity", icon: Rows3 },
  { path: "/settings", id: "account_tab_settings", label: "Settings", icon: Settings },
]

function AccountTabBar() {
  const { pathname } = useLocation()
  return (
    <nav aria-label="Account" className="grid grid-cols-3 gap-1 px-2 pt-1.5">
      {accountTabs.map((accountTab) => {
        const isCurrentTab = accountTab.path === pathname
        const TabIcon = accountTab.icon
        return (
          <Link
            key={accountTab.path}
            id={accountTab.id}
            to={accountTab.path}
            aria-current={isCurrentTab ? "page" : undefined}
            className={cn(
              "relative flex min-h-14 flex-col items-center justify-center gap-0.5 rounded-2xl text-xs font-medium outline-none",
              "transition-colors focus-visible:ring-[3px] focus-visible:ring-ring/50",
              isCurrentTab ? "text-foreground" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {isCurrentTab ? (
              <motion.span
                layoutId="account_tab_current_pill"
                aria-hidden="true"
                transition={settleSpring}
                style={{ borderRadius: 16 }}
                className="absolute inset-0 bg-muted"
              />
            ) : null}
            <TabIcon className="relative size-5" strokeWidth={isCurrentTab ? 2.4 : 2} aria-hidden="true" />
            <span className="relative">{accountTab.label}</span>
          </Link>
        )
      })}
    </nav>
  )
}

// The tab bar shows on its own three routes, signed in. PageColumn asks, so no page opts in by itself and a payer page
// (/i/, /l/) never gets it.
function useAccountTabBarIsShown(): boolean {
  const { accountSession } = useAccountSession()
  const { pathname } = useLocation()
  return accountSession !== null && accountTabs.some((accountTab) => accountTab.path === pathname)
}

// Whether a scroller has content hidden above or below its view, for PageColumn's hairlines under the top bar and over
// the footer: a row cut off at a pinned bar reads as broken unless the bar's edge says "more under here". Measured on
// scroll and whenever the scroller or its content resizes (a screen swapping state grows or shrinks its content).
function useScrollEdgeVisibility() {
  const [scroller, setScroller] = useState<HTMLElement | null>(null)
  const [scrollEdgeVisibility, setScrollEdgeVisibility] = useState({ contentIsAboveView: false, contentIsBelowView: false })
  useEffect(() => {
    if (!scroller) return
    const measureScrollEdges = () => {
      const contentIsAboveView = scroller.scrollTop > 0
      // A pixel of slack: a fractional scrollHeight can leave scrollTop + clientHeight a hair short at the very end.
      const contentIsBelowView = scroller.scrollTop + scroller.clientHeight < scroller.scrollHeight - 1
      setScrollEdgeVisibility((previous) =>
        previous.contentIsAboveView === contentIsAboveView && previous.contentIsBelowView === contentIsBelowView
          ? previous
          : { contentIsAboveView, contentIsBelowView },
      )
    }
    measureScrollEdges()
    scroller.addEventListener("scroll", measureScrollEdges, { passive: true })
    const resizeObserver = new ResizeObserver(measureScrollEdges)
    resizeObserver.observe(scroller)
    for (const scrollerChild of scroller.children) resizeObserver.observe(scrollerChild)
    return () => {
      scroller.removeEventListener("scroll", measureScrollEdges)
      resizeObserver.disconnect()
    }
  }, [scroller])
  return { setScroller, ...scrollEdgeVisibility }
}
