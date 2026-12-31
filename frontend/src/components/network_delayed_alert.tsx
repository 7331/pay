// Shown while this server has trouble reading the network: a payment still arrives, it only counts later. Before the pick,
// which is final, and again while the payment is awaited or confirming.
import { TriangleAlert } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { useChainStatuses } from "@/hooks/use_chain_list"
import type { InvoiceChain } from "@/lib/api_types"
import { cn } from "@/lib/class_names"
import { readPayerStrings } from "@/lib/payer_language"

export function NetworkDelayedAlert({ chain, className }: { chain: InvoiceChain; className?: string }) {
  const chainStatuses = useChainStatuses({ isWatching: true })
  if (chainStatuses[chain.id] !== "delayed") return null
  return (
    <Alert data-testid="invoice_network_delayed_alert" role="status" className={cn("border-warning/40 bg-warning/10 text-foreground", className)}>
      <TriangleAlert className="text-warning" />
      <AlertDescription className="text-[15px] text-foreground">{readPayerStrings().networkDelayed(chain.name)}</AlertDescription>
    </Alert>
  )
}
