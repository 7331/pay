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

  const fetchPage = useCallback(
    (cursor: string | null, limit: number) => {
      const query = new URLSearchParams({ limit: String(limit) })
      if (cursor !== null) query.set("cursor", cursor)
      return fetchApiJson<ListPage<Row>>(`${path}?${query}`)
    },
    [path],
  )

  const loadShownRows = useCallback(async () => {
    const wantedRowCount = Math.max(loadedPosition.current.rowCount, pageSize)
    const freshRows: Row[] = []
    let cursor: string | null = null
    try {
      do {
        const page: ListPage<Row> = await fetchPage(cursor, Math.min(wantedRowCount - freshRows.length, largestPageSize))
        freshRows.push(...page.items)
        cursor = page.next_cursor
      } while (cursor !== null && freshRows.length < wantedRowCount)
    } catch (failure) {
      setLoadError(describeError(failure))
      return
    }
    loadedPosition.current = { rowCount: freshRows.length, nextCursor: cursor }
    setRows(freshRows)
    setNextCursor(cursor)
    setLoadError("")
  }, [fetchPage])

  const loadNextPage = useCallback(async () => {
    const { rowCount, nextCursor: cursor } = loadedPosition.current
    if (cursor === null) return
    try {
      const page = await fetchPage(cursor, pageSize)
      loadedPosition.current = { rowCount: rowCount + page.items.length, nextCursor: page.next_cursor }
      setRows((currentRows) => currentRows && [...currentRows, ...page.items])
      setNextCursor(page.next_cursor)
      setOlderRowsLoadError("")
    } catch (failure) {
      setOlderRowsLoadError(describeError(failure))
    }
  }, [fetchPage])

  useEffect(() => {
    lastRequest.current = lastRequest.current.then(loadShownRows)
  }, [loadShownRows, reloadCount])

  const reloadShownRows = useCallback(() => {
    setLoadError("")
    lastRequest.current = lastRequest.current.then(loadShownRows)
  }, [loadShownRows])

  const firstPageIsMissing = rows === null
  const loadOlderRows = useCallback(() => {
    setOlderRowsAreLoading(true)
    lastRequest.current = lastRequest.current.then(firstPageIsMissing ? loadShownRows : loadNextPage).then(() => setOlderRowsAreLoading(false))
  }, [firstPageIsMissing, loadShownRows, loadNextPage])

  const changeRow = useCallback((rowId: string, change: (row: Row) => Row) => {
    setRows((currentRows) => currentRows?.map((row) => (row.id === rowId ? change(row) : row)) ?? null)
  }, [])

  return { rows, loadError, reloadShownRows, hasOlderRows: nextCursor !== null, olderRowsAreLoading, olderRowsLoadError, loadOlderRows, changeRow }
}
