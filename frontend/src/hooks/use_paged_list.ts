// One of the account's lists (`{items, next_cursor}`, the server's order): its first page at once, the next one on "Load
// older". A reload reads as many rows as are shown, so a row on an older page is brought up to date too.
import { useCallback, useEffect, useRef, useState } from "react"

import { describeError, fetchApiJson } from "@/lib/api_client"

const pageSize = 50
// The most rows the API answers at once.
const largestPageSize = 200

interface ListPage<Row> {
  items: Row[]
  next_cursor: string | null
}

export interface PagedList<Row> {
  // Null until the first page answers.
  rows: Row[] | null
  // The last read of the shown rows failed; rows read before it stay.
  loadError: string
  reloadShownRows(): void
  hasOlderRows: boolean
  olderRowsAreLoading: boolean
  olderRowsLoadError: string
  // Reads the first page instead when that one failed.
  loadOlderRows(): void
  // For a change known before the next reload: an action's answer, or a live event.
  changeRow(rowId: string, change: (row: Row) => Row): void
}

// `path` is one list for the caller's whole life (a caller that shows another list is keyed by it); a changed
// `reloadCount` reads the shown rows again.
export function usePagedList<Row extends { id: string }>(path: string, reloadCount = 0): PagedList<Row> {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [loadError, setLoadError] = useState("")
  const [olderRowsAreLoading, setOlderRowsAreLoading] = useState(false)
  const [olderRowsLoadError, setOlderRowsLoadError] = useState("")
  // What the next request starts from. Requests run one after another, so a reload and an older page never mix.
  const loadedPosition = useRef<{ rowCount: number; nextCursor: string | null }>({ rowCount: 0, nextCursor: null })
  const lastRequest = useRef<Promise<void>>(Promise.resolve())

  // A click or a live event can change a row while the server is sending an older copy of it.
  const changesDuringRead = useRef<Map<string, (row: Row) => Row> | null>(null)

  const loadRows = useCallback(async (which: "shown" | "older") => {
    const { rowCount, nextCursor } = loadedPosition.current
    if (which === "older" && nextCursor === null) return
    const wantedRowCount = which === "older" ? pageSize : Math.max(rowCount, pageSize)
    const freshRows: Row[] = []
    let cursor = which === "older" ? nextCursor : null
    const changes = new Map<string, (row: Row) => Row>()
    changesDuringRead.current = changes
    try {
      do {
        const limit = Math.min(wantedRowCount - freshRows.length, largestPageSize)
        const query = new URLSearchParams({ limit: String(limit) })
        if (cursor !== null) query.set("cursor", cursor)
        const page = await fetchApiJson<ListPage<Row>>(`${path}?${query}`)
        freshRows.push(...page.items)
        cursor = page.next_cursor
      } while (which === "shown" && cursor !== null && freshRows.length < wantedRowCount)
    } catch (failure) {
      if (which === "shown") setLoadError(describeError(failure))
      else setOlderRowsLoadError(describeError(failure))
      return
    } finally {
      changesDuringRead.current = null
    }
    const updatedRows = freshRows.map((row) => changes.get(row.id)?.(row) ?? row)
    loadedPosition.current = { rowCount: (which === "older" ? rowCount : 0) + updatedRows.length, nextCursor: cursor }
    if (which === "older") {
      setRows((currentRows) => currentRows && [...currentRows, ...updatedRows])
    } else {
      setRows(updatedRows)
      setLoadError("")
    }
    setNextCursor(cursor)
    setOlderRowsLoadError("")
  }, [path])

  const reloadShownRows = useCallback(() => {
    lastRequest.current = lastRequest.current.then(() => loadRows("shown"))
  }, [loadRows])

  useEffect(reloadShownRows, [reloadShownRows, reloadCount])

  const firstPageIsMissing = rows === null
  const loadOlderRows = useCallback(() => {
    setOlderRowsAreLoading(true)
    lastRequest.current = lastRequest.current
      .then(() => loadRows(firstPageIsMissing ? "shown" : "older"))
      .finally(() => setOlderRowsAreLoading(false))
  }, [firstPageIsMissing, loadRows])

  const changeRow = useCallback((rowId: string, change: (row: Row) => Row) => {
    const changes = changesDuringRead.current
    if (changes) {
      const earlier = changes.get(rowId)
      changes.set(rowId, earlier ? (row) => change(earlier(row)) : change)
    }
    setRows((currentRows) => currentRows?.map((row) => (row.id === rowId ? change(row) : row)) ?? null)
  }, [])

  return { rows, loadError, reloadShownRows, hasOlderRows: nextCursor !== null, olderRowsAreLoading, olderRowsLoadError, loadOlderRows, changeRow }
}
