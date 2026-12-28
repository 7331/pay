// The time now on the server's clock, refreshed once a second, for countdowns and for screens that change when a
// deadline passes.
import { useEffect, useState } from "react"

import { readServerTimeMilliseconds } from "@/lib/server_clock"

export function useCurrentTimeEverySecond(): number {
  const [currentTimeMilliseconds, setCurrentTimeMilliseconds] = useState(readServerTimeMilliseconds)
  useEffect(() => {
    const intervalId = window.setInterval(() => setCurrentTimeMilliseconds(readServerTimeMilliseconds()), 1000)
    return () => window.clearInterval(intervalId)
  }, [])
  return currentTimeMilliseconds
}
