// Holds who is signed in for every page. The cookie is HttpOnly, so the app learns it from
// GET /api/v1/sessions/current once at start and after every sign-in, sign-up or sign-out.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { AccountSessionContext, type AccountSessionReadState, type AccountSheetState } from "@/hooks/use_account_session"
import { fetchApiJson, sessionHasEnded } from "@/lib/api_client"
import type { AccountSession, UpdateAccountRequest } from "@/lib/api_types"
import { readCurrentAccountSession } from "@/lib/passkey_access"

export function AccountSessionProvider({ children }: { children: ReactNode }) {
  const [accountSession, setAccountSession] = useState<AccountSession | null>(null)
  const [sessionReadState, setSessionReadState] = useState<AccountSessionReadState>("loading")
  const [accountSheetState, setAccountSheetState] = useState<AccountSheetState>("closed")
  const [signUpPayoutAddressSuggestion, setSignUpPayoutAddressSuggestion] = useState("")

  // Reads are numbered as they leave: one that left before the newest known session (a later read's, or a sign-in's,
  // sign-out's or save's) is older than it and is dropped.
  const newestReadNumber = useRef(0)
  const newestKnownReadNumber = useRef(0)

  const applyAccountSession = useCallback((nextAccountSession: AccountSession | null) => {
    setAccountSession(nextAccountSession)
    setSessionReadState("known")
    // The address typed before signing in is this account's now, never the next sign-up's.
    if (nextAccountSession) setSignUpPayoutAddressSuggestion("")
  }, [])

  const changeAccountSession = useCallback(
    (nextAccountSession: AccountSession | null) => {
      newestKnownReadNumber.current = newestReadNumber.current
      applyAccountSession(nextAccountSession)
    },
    [applyAccountSession],
  )

  // The state changes in the promise callbacks, once the server answers, never synchronously in the effect below.
  const refreshAccountSession = useCallback(() => {
    newestReadNumber.current += 1
    const readNumber = newestReadNumber.current
    return readCurrentAccountSession().then(
      (currentAccountSession) => {
        if (readNumber <= newestKnownReadNumber.current) return
        newestKnownReadNumber.current = readNumber
        applyAccountSession(currentAccountSession)
      },
      (readFailure: unknown) => {
        // Only the API's own "signed out" signs the page out; without an answer it keeps the session it has.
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

  const saveAccountSettings = useCallback(
    async (changedSettings: UpdateAccountRequest) => {
      try {
        changeAccountSession(await fetchApiJson<AccountSession>("/api/v1/account", { method: "PATCH", body: changedSettings }))
      } catch (saveFailure) {
        await refreshSessionIfEnded(saveFailure)
        throw saveFailure
      }
    },
    [changeAccountSession, refreshSessionIfEnded],
  )

  const contextValue = useMemo(
    () => ({
      accountSession,
      sessionReadState,
      setAccountSession: changeAccountSession,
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
      changeAccountSession,
      refreshAccountSession,
      refreshSessionIfEnded,
      saveAccountSettings,
      accountSheetState,
      signUpPayoutAddressSuggestion,
    ],
  )
  return <AccountSessionContext.Provider value={contextValue}>{children}</AccountSessionContext.Provider>
}
