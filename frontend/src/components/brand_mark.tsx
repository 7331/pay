import { Link } from "react-router"

export function BrandMark({ linksHome = true }: { linksHome?: boolean }) {
  const brandText = (
    <span className="text-[17px] font-semibold tracking-tight">
      Pay
    </span>
  )
  if (!linksHome) return brandText
  return (
    <Link to="/" className="-mx-2 flex min-h-11 items-center rounded-lg px-2">
      {brandText}
    </Link>
  )
}
