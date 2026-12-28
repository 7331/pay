// `/activity` (PLAN.md sections 8.1 and 10): "Paid today" and the stream's state on one line, "Needs you"
// (needs_you_section.tsx), the account's invoices ("Invoices", account_invoice_list.tsx), its quantity links and
// schedules ("Links", payment_link_list.tsx and schedule_list.tsx), its customers' deposit addresses ("Customers",
// deposit_address_list.tsx, PLAN.md section 17) and its events ("Updates", account_event_list.tsx). Every list is read a
// page at a time (use_paged_list.ts) and again after live events. The events arrive over SSE: after `caught_up`, each
// new one is a toast and, once allowed on the bell, a browser notification while the tab is open.
import { BellRing } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { useCallback, useEffect, useRef, useState } from "react"
import { useLocation } from "react-router"

import { PageColumn } from "@/components/page_column"
import { SignInGate } from "@/components/sign_in_gate"
import { SiteTopBar } from "@/components/site_top_bar"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useAccountSession } from "@/hooks/use_account_session"
import { usePagedList } from "@/hooks/use_paged_list"
import { followAccountEventStream, type EventStreamConnectionState } from "@/lib/account_event_stream"
import { formatFiatAmount } from "@/lib/amount_formatting"
import { describeError } from "@/lib/api_client"
import type { AccountEvent, AccountInvoice, AccountPaymentLink, AccountSchedule, DepositAddress } from "@/lib/api_types"
import { popSpring } from "@/lib/motion_presets"
import { readNotificationPermission, showBrowserNotification, showEventToast } from "@/pages/account_activity/account_event_alerts"
import { AccountEventList } from "@/pages/account_activity/account_event_list"
import { AccountInvoiceList } from "@/pages/account_activity/account_invoice_list"
import { AccountDepositAddressList } from "@/pages/account_activity/deposit_address_list"
import { InvoiceActionsOverlay } from "@/pages/account_activity/invoice_actions_overlay"
import { findAccountEventHref, findAccountEventInvoiceId } from "@/pages/account_activity/invoice_descriptions"
import { NeedsYouSection } from "@/pages/account_activity/needs_you_section"
import { AccountPaymentLinkList } from "@/pages/account_activity/payment_link_list"
import { AccountScheduleList } from "@/pages/account_activity/schedule_list"
import { useAccountMoneroWallets } from "@/pages/account_activity/use_account_monero_wallets"

const liveReloadDelayMilliseconds = 1000
const paidStatuses = new Set(["paid", "overpaid"])

// For screen readers only; on screen the stream's state is the dot (and "Reconnecting…" while it is).
const connectionLabels: Record<EventStreamConnectionState, string> = {
  connecting: "Connecting…",
  live: "Live",
  reconnecting: "Reconnecting…",
  signed_out: "Signed out",
  refused: "Not live in this tab",
}

// Sums what was paid today by the time it was paid, not when the invoice was made.
function sumPaidTodayUsd(invoices: AccountInvoice[]): string {
  const todayText = new Date().toDateString()
  const totalCents = invoices
    .filter(
      (invoice) => paidStatuses.has(invoice.status) && invoice.estimated_value.usd !== null && invoice.paid_at !== null && new Date(invoice.paid_at).toDateString() === todayText,
    )
    .reduce((sumCents, invoice) => sumCents + Math.round(Number(invoice.estimated_value.usd) * 100), 0)
  return formatFiatAmount((totalCents / 100).toFixed(2), "USD")
}

export function AccountActivityPage() {
  const { accountSession, sessionIsLoading } = useAccountSession()
  if (!accountSession) {
    return (
      <PageColumn topBar={<SiteTopBar />}>
        {sessionIsLoading ? (
          <Skeleton className="mt-12 h-10 w-56" />
        ) : (
          <SignInGate title="Your activity" />
        )}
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
  const startingTabValue = opensAtSchedules ? "payment_links" : "invoices"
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
  const { moneroWalletsNeedingLookahead, confirmWidenedLookahead } = useAccountMoneroWallets(liveReloadCount)
  const [liveEvents, setLiveEvents] = useState<AccountEvent[]>([])
  const [eventsCaughtUp, setEventsCaughtUp] = useState(false)
  const [connectionState, setConnectionState] = useState<EventStreamConnectionState>("connecting")
  const [eventStreamRefusal, setEventStreamRefusal] = useState("")
  const [notificationPermission, setNotificationPermission] = useState(readNotificationPermission)
  const [openedInvoiceId, setOpenedInvoiceId] = useState<string | null>(null)
  const liveReloadTimer = useRef<number | undefined>(undefined)
  const { rows: invoices, changeRow: changeInvoice } = invoiceList
  const loadedInvoicesRef = useRef<AccountInvoice[] | null>(null)
  useEffect(() => {
    loadedInvoicesRef.current = invoices
  }, [invoices])

  // A toast's "View", a notification and an Updates row all open the same thing: the invoice's overlay here
  // when it is in the list, else (older than the list reaches) the invoice page in a new tab.
  // An invoice event opens that invoice's overlay (or a new tab when it is older than the loaded list); an account
  // event without an invoice (the payout address changed) opens its page; an operator alert opens the invoice it names.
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
      onStreamRefused(refusal) {
        setEventStreamRefusal(describeError(refusal))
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

  // Only this open page pops them: there is no push to a closed page (2026-10-13).
  async function askForNotificationPermission() {
    await Notification.requestPermission()
    setNotificationPermission(Notification.permission)
  }

  const openedInvoice = invoices?.find((invoice) => invoice.id === openedInvoiceId) ?? null

  return (
    <PageColumn topBar={<SiteTopBar />}>
      <section className="mt-3 flex min-h-11 items-center justify-between gap-3">
        <p className="text-[15px] text-muted-foreground">
          Paid today{" "}
          <span data-testid="paid_today_total" className="font-semibold text-foreground tabular-nums">
            {invoices ? sumPaidTodayUsd(invoices) : "…"}
          </span>
        </p>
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
      {eventStreamRefusal ? (
        <p data-testid="event_stream_refusal" role="alert" className="text-sm text-muted-foreground">
          {eventStreamRefusal}
        </p>
      ) : null}

      {invoices ? (
        <NeedsYouSection
          invoices={invoices}
          onResolveInvoice={setOpenedInvoiceId}
          moneroWalletsNeedingLookahead={moneroWalletsNeedingLookahead}
          onConfirmMoneroLookahead={confirmWidenedLookahead}
        />
      ) : null}

      <Tabs defaultValue={startingTabValue} className="mt-4 flex-1">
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
          <AccountInvoiceList invoiceList={invoiceList} paymentLinks={paymentLinkList.rows ?? []} onOpenInvoice={setOpenedInvoiceId} />
        </TabsContent>
        <TabsContent value="payment_links" className="mt-3">
          <AccountPaymentLinkList paymentLinkList={paymentLinkList} liveReloadCount={liveReloadCount} />
          {/* Repeating invoices sit under the links: five tabs don't fit a 390 px phone (PLAN.md section 18). */}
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
