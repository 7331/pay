// `PATCH /api/v1/account` for `/settings`' sheets: each sends only the fields it changed. `null` clears a value back to
// the default.
import { fetchApiJson, sessionHasEnded } from "@/lib/api_client"
import type { AccountSession, UpdateAccountRequest } from "@/lib/api_types"

// The new session on success; a 401 refreshes the session (the page then shows the sign-in gate) and still throws, so
// the sheet stays as it was.
export async function saveAccountSettings(
  changedSettings: UpdateAccountRequest,
  refreshAccountSession: () => Promise<unknown>,
): Promise<AccountSession> {
  try {
    return await fetchApiJson<AccountSession>("/api/v1/account", { method: "PATCH", body: changedSettings })
  } catch (saveFailure) {
    if (sessionHasEnded(saveFailure)) await refreshAccountSession()
    throw saveFailure
  }
}
