import { convertBaseUnitsToDecimal, convertDecimalToBaseUnits, isPlainDecimalString } from "@/lib/amount_formatting"
import type { PublicInvoice } from "@/lib/api_types"

// What the chain has shown: the final amount plus every payment not final yet (while `confirming` the API's
// `amount_received` is still "0" and the money seen is only in `payments`); null with nothing seen.
export function sumSeenAmount(invoice: PublicInvoice): string | null {
  const decimals = invoice.asset?.decimals
  if (decimals === undefined) return null
  const pendingAmounts = invoice.payments.filter((payment) => !payment.is_final).map((payment) => payment.amount)
  const seenBaseUnits = [invoice.amount_received ?? "0", ...pendingAmounts]
    .filter(isPlainDecimalString)
    .reduce((sumBaseUnits, amount) => sumBaseUnits + convertDecimalToBaseUnits(amount, decimals), 0n)
  return seenBaseUnits > 0n ? convertBaseUnitsToDecimal(seenBaseUnits, decimals) : null
}
