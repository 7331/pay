// An accepted-shortfall field's text as the API reads it. The field is a text field (`inputMode="decimal"`), not
// `type="number"`: a number field the browser cannot parse ("0,5" where the browser's locale writes a dot) reads as
// "", which would quietly mean "the network's default". A shortfall is at most 5 with two decimals, so it has no digit
// grouping, and one "," is its decimal comma.
export function normalizeUnderpaymentTolerancePercentText(percentText: string): string {
  return percentText.trim().replace(",", ".")
}

// The sentence under the field, "" for a text the API takes; an empty one means the default.
export function describeUnderpaymentTolerancePercentProblem(percentText: string): string {
  const normalizedText = normalizeUnderpaymentTolerancePercentText(percentText)
  if (!normalizedText || (/^\d+(\.\d{1,2})?$/.test(normalizedText) && Number(normalizedText) <= 5)) return ""
  return "From 0 to 5, at most 2 decimals, or empty for the default."
}
