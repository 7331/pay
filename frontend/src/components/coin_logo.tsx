// A coin's logo from the API's `logo_url`, with the symbol's initials when it has none or it does not load, so such a coin
// still looks deliberate.
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import type { components } from "@/lib/generated/api_schema"
import { cn } from "@/lib/class_names"

export function CoinLogo({ asset, className }: { asset: components["schemas"]["ChainAsset"]; className?: string }) {
  return (
    <Avatar className={cn("size-10 after:border-transparent", className)}>
      <AvatarImage src={asset.logo_url ?? undefined} alt="" />
      <AvatarFallback className="bg-foreground/[0.06] text-[11px] font-semibold tracking-tight text-foreground/70">
        {asset.symbol.replace(/[^A-Za-z0-9]/g, "").slice(0, 3).toUpperCase()}
      </AvatarFallback>
    </Avatar>
  )
}
