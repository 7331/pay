// "Held up" on a customer address while a sweep of its money failed and the operator moves it by hand (PLAN.md
// section 17); nothing otherwise, since an address is always on.
import { Badge } from "@/components/ui/badge"
import type { DepositAddress } from "@/lib/api_types"

export function DepositAddressHeldUpBadge({ depositAddress }: { depositAddress: DepositAddress }) {
  if (!depositAddress.is_sweep_blocked) return null
  return (
    <Badge variant="secondary" className="h-6 rounded-full bg-destructive/15 px-2.5 text-destructive">
      Held up
    </Badge>
  )
}
