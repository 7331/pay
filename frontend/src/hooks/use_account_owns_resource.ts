// Whether the signed-in account made the invoice or payment link a payer page shows: the account's own route answers
// only its owner, and 404 anyone else.
import { useEffect, useState } from "react"

import { useAccountSession } from "@/hooks/use_account_session"
import { fetchApiJson, findApiError } from "@/lib/api_client"

const notTheOwnerStatuses = new Set([400, 401, 404])

// `resourcePath` null asks nothing (the tab that made it already knows).
export function useAccountOwnsResource(resourcePath: string | null): boolean {
  const { accountSession } = useAccountSession()
  const username = accountSession?.username ?? null
  const ownershipKey = username !== null && resourcePath !== null ? `${username} ${resourcePath}` : null
  const [ownedKey, setOwnedKey] = useState<string | null>(null)

  useEffect(() => {
    if (ownershipKey === null || resourcePath === null) return
    let isCurrent = true
    fetchApiJson<unknown>(resourcePath).then(
      () => isCurrent && setOwnedKey(ownershipKey),
      (failure: unknown) => {
        // The page stays the payer's view, which works for the maker too.
        if (!notTheOwnerStatuses.has(findApiError(failure)?.httpStatus ?? 0)) console.error("Couldn't tell whether this account made the page's link.", failure)
      },
    )
    return () => {
      isCurrent = false
    }
  }, [ownershipKey, resourcePath])

  return ownershipKey !== null && ownedKey === ownershipKey
}
