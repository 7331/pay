// The same terms apply to a single invoice and to a network's defaults.
export const minimumLifetimeMinutes = 5
export const maximumLifetimeMinutes = 720
export const secondsPerMinute = 60

export function isValidLifetimeMinutes(minutes: number): boolean {
  return Number.isInteger(minutes) && minutes >= minimumLifetimeMinutes && minutes <= maximumLifetimeMinutes
}

// The shortfall has no digit grouping. A comma in the text field is a decimal separator.
export function normalizeUnderpaymentTolerancePercentText(percentText: string): string {
  return percentText.trim().replace(",", ".")
}

export function describeUnderpaymentTolerancePercentProblem(percentText: string): string {
  const normalizedText = normalizeUnderpaymentTolerancePercentText(percentText)
  if (!normalizedText || (/^\d+(\.\d{1,2})?$/.test(normalizedText) && Number(normalizedText) <= 5)) return ""
  return "From 0 to 5, at most 2 decimals, or empty for the default."
}
