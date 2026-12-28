// The server's clock, for deadlines: a device clock can run minutes off, and a payer must not see "Expired" on an
// invoice the server still takes money for. Every API answer's `Date` header
// (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Date) moves this clock; before the first answer
// it is the device's own.
let serverAheadOfDeviceMilliseconds = 0

// The header holds whole seconds and was written between sending and receiving, so it only bounds the difference: the
// one we have stays while it fits, so a countdown doesn't jump with every poll.
export function noteServerDate(dateHeader: string | null, { sentAtMilliseconds }: { sentAtMilliseconds: number }): void {
  const serverMilliseconds = dateHeader === null ? Number.NaN : Date.parse(dateHeader)
  if (Number.isNaN(serverMilliseconds)) return
  const leastAhead = serverMilliseconds - Date.now()
  const mostAhead = serverMilliseconds + 1000 - sentAtMilliseconds
  if (serverAheadOfDeviceMilliseconds >= leastAhead && serverAheadOfDeviceMilliseconds <= mostAhead) return
  serverAheadOfDeviceMilliseconds = (leastAhead + mostAhead) / 2
}

export function readServerTimeMilliseconds(): number {
  return Date.now() + serverAheadOfDeviceMilliseconds
}
