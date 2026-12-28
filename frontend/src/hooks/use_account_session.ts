// Who is signed in, shared by every page and the account sheet. The context lives here and the provider in
// components/account_session_provider.tsx, so the provider file exports only a component (React Fast Refresh).
import { createContext, useContext } from "react"

import type { AccountSession, UpdateAccountRequest } from "@/lib/api_types"

// "unanswered": the first read got no answer, so nobody knows yet whether this browser is signed in.
export type AccountSessionReadState = "loading" | "unanswered" | "known"

// Signed out the sheet opens on the passkey sign-in; "New here?" elsewhere opens it with the sign-up form shown.
export type AccountSheetState = "closed" | "open" | "open_on_sign_up"

export interface AccountSessionContextValue {
  accountSession: AccountSession | null
  sessionReadState: AccountSessionReadState
  setAccountSession(accountSession: AccountSession | null): void
  refreshAccountSession(): Promise<void>
  // Whether an account call failed because the session is over. The session is read again then, so the page shows the
  // sign-in gate and the caller has nothing to say.
  refreshSessionIfEnded(failure: unknown): Promise<boolean>
  // A payout change needs its own passkey check. A reply for a previous account is dropped.
  saveAccountSettings(changedSettings: UpdateAccountRequest | Pick<AccountSession, "payout_address">): Promise<AccountSession | null>
  accountSheetState: AccountSheetState
  setAccountSheetState(accountSheetState: AccountSheetState): void
  // A valid receiver address typed on `/`: the sign-up form starts its payout address from it ("" for none).
  signUpPayoutAddressSuggestion: string
  setSignUpPayoutAddressSuggestion(payoutAddress: string): void
}

export const AccountSessionContext = createContext<AccountSessionContextValue | null>(null)

export function useAccountSession(): AccountSessionContextValue {
  const contextValue = useContext(AccountSessionContext)
  if (!contextValue) throw new Error("useAccountSession needs an AccountSessionProvider")
  return contextValue
}
