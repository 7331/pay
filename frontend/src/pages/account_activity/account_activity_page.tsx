// `/activity`: "Paid today" and the stream's state on one line, "Needs you", and one tab per list. Every list is read a
// page at a time and again after live events. The events arrive over SSE: after `caught_up`, each new one is a toast
// and, once allowed on the bell, a browser notification while the tab is open.
import { BellRing } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { useCallback, useEffect, useRef, useState } from "react"
import { useLocation } from "react-router"
import { toast } from "sonner"

import { LoadState } from "@/components/load_state"
import { PageColumn } from "@/components/page_column"
import { SignInGate } from "@/components/sign_in_gate"
import { SiteTopBar } from "@/components/site_top_bar"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Item, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useAccountResource } from "@/hooks/use_account_resource"
import { useAccountSession } from "@/hooks/use_account_session"
import { useCurrentTimeEverySecond } from "@/hooks/use_current_time_every_second"
import { type PagedList, usePagedList } from "@/hooks/use_paged_list"
import { type EventStreamConnectionState, followAccountEventStream } from "@/lib/account_event_stream"
import { formatFiatAmount } from "@/lib/amount_formatting"
import { fetchApiJson } from "@/lib/api_client"
import type { AccountEvent, AccountInvoice, AccountInvoicePage, AccountPaymentLink, AccountSchedule, DepositAddress } from "@/lib/api_types"
import { cn } from "@/lib/class_names"
import { popSpring } from "@/lib/motion_presets"
import { formatShortTime } from "@/lib/time_formatting"
import { AccountInvoiceList, InvoiceActionsOverlay } from "@/pages/account_activity/account_invoice_list"
import { LoadOlderButton } from "@/pages/account_activity/account_list_parts"
import { AccountDepositAddressList } from "@/pages/account_activity/deposit_address_list"
import {
  accountEventTitles,
  type AccountEventTone,
  accountEventTones,
  describeAccountEventLine,
  describeInvoiceAmount,
  describeInvoiceLine,
  findAccountEventHref,
  findAccountEventInvoiceId,
} from "@/pages/account_activity/invoice_descriptions"
import { NeedsYouSection } from "@/pages/account_activity/needs_you_section"
import { AccountPaymentLinkList } from "@/pages/account_activity/payment_link_list"
import { AccountScheduleList } from "@/pages/account_activity/schedule_list"
import { statusIsPaid } from "@/pages/invoice_payment/invoice_rules"

const liveReloadDelayMilliseconds = 1000

// For screen readers only; on screen the stream's state is the dot (and "Reconnecting…" while it is).
const connectionLabels: Record<EventStreamConnectionState, string> = {
  connecting: "Connecting…",
  live: "Live",
  reconnecting: "Reconnecting…",
  signed_out: "Signed out",
  too_many_streams: "Not live in this tab",
}

export function AccountActivityPage() {
  const { accountSession } = useAccountSession()
  if (!accountSession) {
    return (
      <PageColumn topBar={<SiteTopBar />}>
        <SignInGate title="Your activity" />
      </PageColumn>
    )
  }
  // Keyed by account: another account's sign-in starts from an empty page and its own stream.
  return <SignedInAccountActivity key={accountSession.username} />
}

function SignedInAccountActivity() {
  const { refreshAccountSession } = useAccountSession()
  // `/activity#schedules` (where `/` goes after setting up a repeating invoice) opens the Links tab at its repeating
  // invoices.
  const opensAtSchedules = useLocation().hash === "#schedules"
  // Counts the debounced reloads after live events: every list reads its shown rows again with it.
  const [liveReloadCount, setLiveReloadCount] = useState(0)
  const invoiceList = usePagedList<AccountInvoice>("/api/v1/invoices", liveReloadCount)
  const paymentLinkList = usePagedList<AccountPaymentLink>("/api/v1/payment-links", liveReloadCount)
  const scheduleList = usePagedList<AccountSchedule>("/api/v1/schedules", liveReloadCount)
  // The links above the repeating invoices push them down when they answer.
  const linksAreShown = paymentLinkList.rows !== null
  useEffect(() => {
    if (opensAtSchedules && linksAreShown) document.getElementById("schedules")?.scrollIntoView({ block: "start" })
  }, [opensAtSchedules, linksAreShown])
  const depositAddressList = usePagedList<DepositAddress>("/api/v1/deposit-addresses", liveReloadCount)
  // The stream brings the new events, so the history is read once.
  const eventHistory = usePagedList<AccountEvent>("/api/v1/events")
  const [liveEvents, setLiveEvents] = useState<AccountEvent[]>([])
  const [eventsCaughtUp, setEventsCaughtUp] = useState(false)
  const [connectionState, setConnectionState] = useState<EventStreamConnectionState>("connecting")
  const [notificationPermission, setNotificationPermission] = useState(readNotificationPermission)
  const [openedInvoiceId, setOpenedInvoiceId] = useState<string | null>(null)
  const liveReloadTimer = useRef<number | undefined>(undefined)
  const { rows: invoices, changeRow: changeInvoice } = invoiceList
  const loadedInvoicesRef = useRef<AccountInvoice[] | null>(null)
  useEffect(() => {
    loadedInvoicesRef.current = invoices
  }, [invoices])

  // A toast's "View", a notification and an Updates row all open the same thing: the overlay of the invoice the event
  // names, or its page in a new tab when the loaded list doesn't reach it; an event without an invoice opens its page.
  const openAccountEvent = useCallback((accountEvent: AccountEvent) => {
    const invoiceId = findAccountEventInvoiceId(accountEvent)
    if (invoiceId === null) {
      const eventHref = findAccountEventHref(accountEvent)
      if (eventHref !== window.location.pathname) window.location.assign(eventHref)
    } else if (loadedInvoicesRef.current?.some((invoice) => invoice.id === invoiceId)) setOpenedInvoiceId(invoiceId)
    else window.open(findAccountEventHref(accountEvent), "_blank", "noopener")
  }, [])

  useEffect(() => {
    const abortController = new AbortController()
    const shownEventIds = new Set<string>()
    void followAccountEventStream(abortController.signal, {
      onAccountEvent(accountEvent, isCaughtUp) {
        if (shownEventIds.has(accountEvent.id)) return
        shownEventIds.add(accountEvent.id)
        // No cap: rows cut from here would fall between the history's first page and the live list, where nothing reads.
        setLiveEvents((currentEvents) => [accountEvent, ...currentEvents])
        // An invoice event carries the invoice as it is now: its row changes at once, ahead of the reload below.
        if (accountEvent.invoice_id !== null) {
          const eventInvoice = accountEvent.data.invoice
          changeInvoice(eventInvoice.id, (invoice) => (eventInvoice.updated_at >= invoice.updated_at ? eventInvoice : invoice))
        }
        if (!isCaughtUp) return
        showEventToast(accountEvent, openAccountEvent)
        showBrowserNotification(accountEvent, openAccountEvent)
        window.clearTimeout(liveReloadTimer.current)
        liveReloadTimer.current = window.setTimeout(() => setLiveReloadCount((currentCount) => currentCount + 1), liveReloadDelayMilliseconds)
      },
      onCaughtUp() {
        setEventsCaughtUp(true)
      },
      onConnectionStateChange(nextConnectionState) {
        setConnectionState(nextConnectionState)
        if (nextConnectionState === "signed_out") void refreshAccountSession()
      },
    })
    return () => {
      abortController.abort()
      window.clearTimeout(liveReloadTimer.current)
    }
  }, [changeInvoice, refreshAccountSession, openAccountEvent])

  // Only this open page pops them: there is no push to a closed page.
  async function askForNotificationPermission() {
    await Notification.requestPermission()
    setNotificationPermission(Notification.permission)
  }

  const openedInvoice = invoices?.find((invoice) => invoice.id === openedInvoiceId) ?? null

  return (
    <PageColumn topBar={<SiteTopBar />}>
      <section className="mt-3 flex min-h-11 items-center justify-between gap-3">
        <PaidTodayTotal reloadCount={liveReloadCount} />
        <div className="flex items-center gap-1">
          <span data-testid="event_stream_state" role="status" className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
            <span className="sr-only">{connectionLabels[connectionState]}</span>
            <AnimatePresence initial={false} mode="popLayout">
              {connectionState === "live" ? (
                <motion.span key="live" aria-hidden="true" className="inline-flex items-center gap-1.5" initial={{ opacity: 0, scale: 0.6 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0 }} transition={popSpring}>
                  <span className="size-2 rounded-full bg-success" />
                  live
                </motion.span>
              ) : connectionState === "reconnecting" ? (
                <motion.span key="reconnecting" aria-hidden="true" className="inline-flex items-center gap-1.5" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
                  <span className="size-2 animate-pulse rounded-full bg-warning" />
                  Reconnecting…
                </motion.span>
              ) : null}
            </AnimatePresence>
          </span>
          {notificationPermission === "default" ? (
            <Button
              id="enable_popups_button"
              type="button"
              variant="ghost"
              size="icon"
              aria-label="Notify me on this device when money arrives"
              title="Notify me on this device"
              className="size-11 rounded-full"
              onClick={() => void askForNotificationPermission()}
            >
              <BellRing className="size-5" />
            </Button>
          ) : null}
        </div>
      </section>
      {connectionState === "too_many_streams" ? (
        <p data-testid="event_stream_error" role="alert" className="text-sm text-muted-foreground">
          Activity is open in too many tabs. Close one and reload this page.
        </p>
      ) : null}

      {invoices ? <NeedsYouSection invoices={invoices} liveReloadCount={liveReloadCount} onResolveInvoice={setOpenedInvoiceId} /> : null}

      <Tabs defaultValue={opensAtSchedules ? "payment_links" : "invoices"} className="mt-4 flex-1">
        {/* 44 px tabs; "Updates", not "Live", which already names the stream state above. */}
        <TabsList className="grid w-full grid-cols-4 group-data-horizontal/tabs:h-[50px]">
          <TabsTrigger value="invoices" className="touch-target-hit-area h-11 text-[15px]">
            Invoices
          </TabsTrigger>
          <TabsTrigger id="payment_links_tab" value="payment_links" className="touch-target-hit-area h-11 text-[15px]">
            Links
          </TabsTrigger>
          <TabsTrigger id="deposit_addresses_tab" value="deposit_addresses" className="touch-target-hit-area h-11 text-[15px]">
            Customers
          </TabsTrigger>
          <TabsTrigger value="events" className="touch-target-hit-area h-11 text-[15px]">
            Updates
          </TabsTrigger>
        </TabsList>
        <TabsContent value="invoices" className="mt-1">
          <AccountInvoiceList invoiceList={invoiceList} paymentLinks={paymentLinkList.rows} onOpenInvoice={setOpenedInvoiceId} />
        </TabsContent>
        <TabsContent value="payment_links" className="mt-3">
          <AccountPaymentLinkList paymentLinkList={paymentLinkList} liveReloadCount={liveReloadCount} />
          {/* Repeating invoices sit under the links: five tabs don't fit a 390 px phone. */}
          <h2 id="schedules" className="mt-6 mb-2 scroll-mt-24 px-1 text-sm font-medium text-muted-foreground">
            Repeating invoices
          </h2>
          <AccountScheduleList scheduleList={scheduleList} liveReloadCount={liveReloadCount} />
        </TabsContent>
        <TabsContent value="deposit_addresses" className="mt-3">
          <AccountDepositAddressList depositAddressList={depositAddressList} liveReloadCount={liveReloadCount} />
        </TabsContent>
        <TabsContent value="events" className="mt-3">
          <AccountEventList liveEvents={liveEvents} eventHistory={eventHistory} eventsCaughtUp={eventsCaughtUp} onOpenAccountEvent={openAccountEvent} />
        </TabsContent>
      </Tabs>

      <InvoiceActionsOverlay
        invoice={openedInvoice}
        onClose={() => setOpenedInvoiceId(null)}
        onInvoiceChange={(nextInvoice) => changeInvoice(nextInvoice.id, () => nextInvoice)}
      />
    </PageColumn>
  )
}

// `/activity`'s "Updates" tab: the live events of the stream and the history (`GET /api/v1/events`) in one list.
const toneDotClassNames: Record<AccountEventTone, string> = {
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-destructive",
  info: "bg-foreground/40",
}

// Each event once, newest first: the stream and a history page can both hold it. Ids are random (`evt_...`), so the
// order is the time each event was recorded, ties broken by id.
function mergeAccountEventsNewestFirst(...accountEventLists: AccountEvent[][]): AccountEvent[] {
  const accountEventById = new Map(accountEventLists.flat().map((accountEvent) => [accountEvent.id, accountEvent]))
  return [...accountEventById.values()].sort(
    (first, second) => new Date(second.created_at).getTime() - new Date(first.created_at).getTime() || second.id.localeCompare(first.id),
  )
}

function AccountEventList({
  liveEvents,
  eventHistory,
  eventsCaughtUp,
  onOpenAccountEvent,
}: {
  liveEvents: AccountEvent[]
  eventHistory: PagedList<AccountEvent>
  eventsCaughtUp: boolean
  onOpenAccountEvent(accountEvent: AccountEvent): void
}) {
  const accountEvents = mergeAccountEventsNewestFirst(...[liveEvents, eventHistory.rows].filter((rows) => rows !== null))
  return (
    <>
      <LoadState name="your updates" loadError={eventHistory.loadError} neverLoaded={eventHistory.rows === null} onRetry={eventHistory.reloadShownRows} />
      {accountEvents.length === 0 && !eventHistory.loadError ? (
        <Empty>
          <EmptyHeader>
            <EmptyTitle>{eventsCaughtUp && eventHistory.rows !== null ? "Quiet so far" : "Connecting…"}</EmptyTitle>
          </EmptyHeader>
        </Empty>
      ) : null}
      {accountEvents.length > 0 ? (
        <ItemGroup id="event_list" className="gap-0 rounded-2xl border">
          {accountEvents.map((accountEvent) => (
            <Item key={accountEvent.id} asChild size="sm" className="min-h-14 rounded-none border-b-border last:border-b-transparent">
              <button type="button" onClick={() => onOpenAccountEvent(accountEvent)} className="w-full text-left">
                <span aria-hidden="true" className={cn("size-2 shrink-0 rounded-full", toneDotClassNames[accountEventTones[accountEvent.type] ?? "info"])} />
                <ItemContent className="min-w-0">
                  <ItemTitle>{accountEventTitles[accountEvent.type] ?? accountEvent.type}</ItemTitle>
                  <ItemDescription className="truncate">{describeAccountEventLine(accountEvent)}</ItemDescription>
                </ItemContent>
                <span className="shrink-0 text-xs text-muted-foreground">{formatShortTime(accountEvent.created_at)}</span>
              </button>
            </Item>
          ))}
        </ItemGroup>
      ) : null}
      <LoadOlderButton id="load_older_events_button" list={eventHistory} />
    </>
  )
}

// Whether this page can pop a notification itself. The constructor exists on Android Chrome and Samsung Internet but
// always throws a TypeError there, so the bell would ask for a permission that never pops anything
// (https://developer.mozilla.org/en-US/docs/Web/API/Notification/Notification#browser_compatibility). Probed only before
// permission is granted: the constructor then shows nothing.
function readNotificationPermission(): NotificationPermission | "unsupported" {
  if (!("Notification" in window)) return "unsupported"
  if (Notification.permission === "default") {
    try {
      new Notification("").close()
    } catch {
      return "unsupported"
    }
  }
  return Notification.permission
}

function showBrowserNotification(accountEvent: AccountEvent, openAccountEvent: (accountEvent: AccountEvent) => void) {
  if (!("Notification" in window) || Notification.permission !== "granted") return
  const title = accountEventTitles[accountEvent.type] ?? accountEvent.type
  let popup: Notification
  try {
    popup =
      accountEvent.invoice_id === null
        ? new Notification(title, { body: describeAccountEventLine(accountEvent), tag: `account_event_${accountEvent.id}` })
        : new Notification(`${title}: ${describeInvoiceAmount(accountEvent.data.invoice)}`, {
            body: describeInvoiceLine(accountEvent.data.invoice) || accountEvent.invoice_id,
            tag: `account_event_${accountEvent.id}`,
          })
  } catch {
    // Most mobile browsers throw a TypeError here (only a service worker may notify there:
    // https://developer.mozilla.org/en-US/docs/Web/API/Notification/Notification); the toast still shows.
    return
  }
  popup.addEventListener("click", () => {
    window.focus()
    openAccountEvent(accountEvent)
    popup.close()
  })
}

function showEventToast(accountEvent: AccountEvent, openAccountEvent: (accountEvent: AccountEvent) => void) {
  const title = accountEventTitles[accountEvent.type] ?? accountEvent.type
  const tone = accountEventTones[accountEvent.type] ?? "info"
  const toastOptions = {
    description: describeAccountEventLine(accountEvent),
    // "View", not "Open": "Open" is also an invoice status a list row could show beside the toast.
    action: { label: "View", onClick: () => openAccountEvent(accountEvent) },
  }
  if (tone === "success") toast.success(title, toastOptions)
  else if (tone === "warning") toast.warning(title, toastOptions)
  else if (tone === "danger") toast.error(title, toastOptions)
  else toast.info(title, toastOptions)
}

// The most rows the API answers at once.
const largestPageSize = 200

async function fetchPaidUsdSince(midnightMilliseconds: number) {
  const paidFrom = new Date(midnightMilliseconds).toISOString()
  let totalCents = 0
  let cursor: string | null = null
  do {
    const query = new URLSearchParams({ paid_from: paidFrom, limit: String(largestPageSize) })
    if (cursor !== null) query.set("cursor", cursor)
    const page: AccountInvoicePage = await fetchApiJson<AccountInvoicePage>(`/api/v1/invoices?${query}`)
    for (const invoice of page.items) {
      if (!statusIsPaid(invoice.status)) continue
      if (invoice.estimated_value.usd === null) throw new Error("A payment is missing its USD price.")
      totalCents += Math.round(Number(invoice.estimated_value.usd) * 100)
    }
    cursor = page.next_cursor
  } while (cursor !== null)
  return { midnightMilliseconds, amount: formatFiatAmount((totalCents / 100).toFixed(2), "USD") }
}

// Keep a total during a failed refresh only if it belongs to today.
function PaidTodayTotal({ reloadCount }: { reloadCount: number }) {
  const midnightMilliseconds = new Date(useCurrentTimeEverySecond()).setHours(0, 0, 0, 0)
  const fetchTotal = useCallback(() => fetchPaidUsdSince(midnightMilliseconds), [midnightMilliseconds])
  const { resource, loadError, reload } = useAccountResource(fetchTotal, reloadCount)
  const total = resource?.midnightMilliseconds === midnightMilliseconds ? resource.amount : null
  return (
    <div className="min-w-0">
      {total !== null || !loadError ? (
        <p className="text-[15px] text-muted-foreground">
          Paid today{" "}
          <span data-testid="paid_today_total" className="font-semibold text-foreground tabular-nums">
            {total ?? "…"}
          </span>
        </p>
      ) : null}
      <LoadState name="today's total" loadError={loadError} neverLoaded={total === null} onRetry={reload} />
    </div>
  )
}
