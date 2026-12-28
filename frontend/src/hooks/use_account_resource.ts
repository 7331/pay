// One of the signed-in account's own things (its webhook, its passkeys), read when the page opens and again on `reload`.
// A reload that fails keeps what was read before and says so in
// `loadError`; a reply that left before the newest known state is older than it and is dropped.
import { useCallback, useEffect, useRef, useState } from "react"

import { describeError, fetchApiJson } from "@/lib/api_client"

// A path for one request, a stable callback for several, or null until the read is needed.
export function useAccountResource<Resource>(source: string | (() => Promise<Resource>) | null, reloadCount = 0) {
  const [resource, setKnownResource] = useState<Resource | null>(null)
  const [loadError, setLoadError] = useState("")
  const newestReadNumber = useRef(0)
  const newestKnownReadNumber = useRef(0)

  // The state changes in the promise callbacks, once the API answers, never synchronously in the effect below.
  const reload = useCallback(() => {
    if (source === null) return Promise.resolve()
    newestReadNumber.current += 1
    const readNumber = newestReadNumber.current
    const request = typeof source === "string" ? fetchApiJson<Resource>(source) : source()
    return request.then(
      (loadedResource) => {
        if (readNumber <= newestKnownReadNumber.current) return
        newestKnownReadNumber.current = readNumber
        setKnownResource(loadedResource)
        setLoadError("")
      },
      (loadFailure: unknown) => {
        if (readNumber <= newestKnownReadNumber.current) return
        newestKnownReadNumber.current = readNumber
        setLoadError(describeError(loadFailure))
      },
    )
  }, [source])

  useEffect(() => {
    void reload()
  }, [reload, reloadCount])

  const setResource = useCallback((nextResource: Resource | ((current: Resource | null) => Resource | null)) => {
    newestKnownReadNumber.current = newestReadNumber.current
    setKnownResource(nextResource)
    setLoadError("")
  }, [])

  return { resource, loadError, reload, setResource }
}
