// Holds who is signed in for every page. The cookie is HttpOnly, so the app learns it from
// GET /api/v1/sessions/current once at start and after every sign-in, sign-up or sign-out.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { AccountSessionContext, type AccountSessionContextValue, type AccountSessionReadState, type AccountSheetState } from "@/hooks/use_account_session"
import { fetchApiJson, sessionHasEnded } from "@/lib/api_client"
import type { AccountSession } from "@/lib/api_types"
import { changePayoutAddressWithPasskey, readCurrentAccountSession } from "@/lib/passkey_access"

export function AccountSessionProvider({ children }: { children: ReactNode }) {
  const [accountSession, setAccountSession] = useState<AccountSession | null>(null)
  const [sessionReadState, setSessionReadState] = useState<AccountSessionReadState>("loading")
  const [accountSheetState, setAccountSheetState] = useState<AccountSheetState>("closed")
  const [signUpPayoutAddressSuggestion, setSignUpPayoutAddressSuggestion] = useState("")

  // Reads are numbered as they leave: one that left before the newest known session (a later read's, or a sign-in's,
  // sign-out's or save's) is older than it and is dropped.
  const newestReadNumber = useRef(0)
  const username = accountSession?.username
  const newestKnownSession = useRef({ readNumber: 0, username })

  const applyAccountSession = useCallback((nextAccountSession: AccountSession | null, readNumber = newestReadNumber.current) => {
    newestKnownSession.current = { readNumber, username: nextAccountSession?.username }
    setAccountSession(nextAccountSession)
    setSessionReadState("known")
    // The address typed before signing in is this account's now, never the next sign-up's.
    if (nextAccountSession) setSignUpPayoutAddressSuggestion("")
  }, [])

  // The state changes in the promise callbacks, once the server answers, never synchronously in the effect below.
  const refreshAccountSession = useCallback(() => {
    newestReadNumber.current += 1
    const readNumber = newestReadNumber.current
    return readCurrentAccountSession().then(
      (currentAccountSession) => {
        if (readNumber <= newestKnownSession.current.readNumber) return
        applyAccountSession(currentAccountSession, readNumber)
      },
      (readFailure: unknown) => {
        // Only the API's own "signed out" signs the page out; without an answer it keeps the session it has.
        if (readNumber <= newestKnownSession.current.readNumber) return
        console.warn("Couldn't read the current session.", readFailure)
        setSessionReadState((readState) => (readState === "known" ? "known" : "unanswered"))
      },
    )
  }, [applyAccountSession])

  useEffect(() => {
    void refreshAccountSession()
  }, [refreshAccountSession])

  // Another tab may have signed in as someone else: the cookie is shared, so this page would act for that account. A
  // session never answered is asked for again the same way.
  const rereadsWhenShown = accountSession !== null || sessionReadState === "unanswered"
  useEffect(() => {
    if (!rereadsWhenShown) return
    function refreshWhenShown() {
      if (document.visibilityState === "visible") void refreshAccountSession()
    }
    document.addEventListener("visibilitychange", refreshWhenShown)
    return () => document.removeEventListener("visibilitychange", refreshWhenShown)
  }, [rereadsWhenShown, refreshAccountSession])

  const refreshSessionIfEnded = useCallback(
    async (failure: unknown) => {
      if (!sessionHasEnded(failure)) return false
      await refreshAccountSession()
      return true
    },
    [refreshAccountSession],
  )

  const saveAccountSettings = useCallback<AccountSessionContextValue["saveAccountSettings"]>(
    async (changedSettings) => {
      try {
        const savedSession = "payout_address" in changedSettings
          ? await changePayoutAddressWithPasskey(changedSettings.payout_address)
          : await fetchApiJson<AccountSession>("/api/v1/account", { method: "PATCH", body: changedSettings })
        // The cookie can change in another tab while a save or a passkey prompt is in progress.
        if (username !== newestKnownSession.current.username) return null
        applyAccountSession(savedSession)
        return savedSession
      } catch (saveFailure) {
        await refreshSessionIfEnded(saveFailure)
        throw saveFailure
      }
    },
    [applyAccountSession, refreshSessionIfEnded, username],
  )

  const contextValue = useMemo(
    () => ({
      accountSession,
      sessionReadState,
      setAccountSession: applyAccountSession,
      refreshAccountSession,
      refreshSessionIfEnded,
      saveAccountSettings,
      accountSheetState,
      setAccountSheetState,
      signUpPayoutAddressSuggestion,
      setSignUpPayoutAddressSuggestion,
    }),
    [
      accountSession,
      sessionReadState,
      applyAccountSession,
      refreshAccountSession,
      refreshSessionIfEnded,
      saveAccountSettings,
      accountSheetState,
      signUpPayoutAddressSuggestion,
    ],
  )
  return <AccountSessionContext.Provider value={contextValue}>{children}</AccountSessionContext.Provider>
}
