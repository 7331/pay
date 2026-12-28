// One of the signed-in account's own things (its webhook, its passkeys), read when the page opens and again on `reload`.
// `path` is one thing for the caller's whole life. A reload that fails keeps what was read before and says so in
// `loadError`; a reply that left before the newest known state is older than it and is dropped.
import { useCallback, useEffect, useRef, useState } from "react"

import { describeError, fetchApiJson } from "@/lib/api_client"

export interface AccountResource<Resource> {
  // Null until the first read answers.
  resource: Resource | null
  loadError: string
  reload(): Promise<void>
  // For a state an action's answer already told us.
  setResource(resource: Resource): void
}

// A changed `reloadCount` reads it again (an account event arrived).
export function useAccountResource<Resource>(path: string, reloadCount = 0): AccountResource<Resource> {
  const [resource, setKnownResource] = useState<Resource | null>(null)
  const [loadError, setLoadError] = useState("")
  const newestReadNumber = useRef(0)
  const newestKnownReadNumber = useRef(0)

  // The state changes in the promise callbacks, once the API answers, never synchronously in the effect below.
  const reload = useCallback(() => {
    newestReadNumber.current += 1
    const readNumber = newestReadNumber.current
    return fetchApiJson<Resource>(path).then(
      (loadedResource) => {
        if (readNumber <= newestKnownReadNumber.current) return
        newestKnownReadNumber.current = readNumber
        setKnownResource(loadedResource)
        setLoadError("")
      },
      (loadFailure: unknown) => {
        if (readNumber > newestKnownReadNumber.current) setLoadError(describeError(loadFailure))
      },
    )
  }, [path])

  useEffect(() => {
    void reload()
  }, [reload, reloadCount])

  const setResource = useCallback((nextResource: Resource) => {
    newestKnownReadNumber.current = newestReadNumber.current
    setKnownResource(nextResource)
    setLoadError("")
  }, [])

  return { resource, loadError, reload, setResource }
}
