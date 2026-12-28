// A live event's toast and, once allowed, its browser notification while `/activity` is open.
import { toast } from "sonner"

import type { AccountEvent } from "@/lib/api_types"
import {
  accountEventTitles,
  accountEventTones,
  describeAccountEventLine,
  describeInvoiceAmount,
  describeInvoiceLine,
} from "@/pages/account_activity/invoice_descriptions"

// Whether this page can pop a notification itself. The constructor exists on Android Chrome and Samsung Internet but
// always throws a TypeError there, and on iOS it works only in a home-screen web app (MDN browser-compat-data,
// api.Notification.Notification, https://developer.mozilla.org/en-US/docs/Web/API/Notification/Notification#browser_compatibility),
// so the bell would ask for a permission that never pops anything. Probed only before permission is granted: then the
// constructor checks permission in parallel and just fires `error`, showing nothing (WHATWG Notifications, "new
// Notification(title, options)" steps 1 and 5, https://notifications.spec.whatwg.org/#dom-notification-notification).
export function readNotificationPermission(): NotificationPermission | "unsupported" {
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

export function showBrowserNotification(accountEvent: AccountEvent, openAccountEvent: (accountEvent: AccountEvent) => void) {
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

export function showEventToast(accountEvent: AccountEvent, openAccountEvent: (accountEvent: AccountEvent) => void) {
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
