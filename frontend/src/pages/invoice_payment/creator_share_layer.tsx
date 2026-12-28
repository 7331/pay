// Opens the share overlay for the tab that made the invoice or quantity link and gives its top bar the way back to it;
// tells the screens when the viewer made it (that tab, or the signed-in account that owns it). Closing the overlay is
// written into the history entry, so a reload shows the payer view with the share icon, not the overlay again.
import { useState, type ReactNode } from "react"
import { useLocation, useNavigate } from "react-router"

import { useAccountOwnsResource } from "@/hooks/use_account_owns_resource"
import {
  buildCreatedInvoiceHistoryState,
  buildMakeAnotherInvoiceHistoryState,
  readCreatedInvoiceShare,
} from "@/hooks/use_created_invoice_share"
import { CreatorShareOverlay } from "@/pages/invoice_payment/creator_share_overlay"
import { InvoiceMakerViewContext } from "@/pages/invoice_payment/invoice_maker_view_context"

// `accountApiPath` is the invoice's or link's route that answers only the account owning it.
export function CreatorShareLayer({ accountApiPath, children }: { accountApiPath: string; children: ReactNode }) {
  const pageLocation = useLocation()
  const navigate = useNavigate()
  const createdShare = readCreatedInvoiceShare(pageLocation.state)
  const [shareOverlayIsOpen, setShareOverlayIsOpen] = useState(() => createdShare !== null && !createdShare.shareOverlayWasClosed)
  const accountOwnsResource = useAccountOwnsResource(createdShare ? null : accountApiPath)

  function changeShareOverlayOpen(nextIsOpen: boolean) {
    setShareOverlayIsOpen(nextIsOpen)
    if (!nextIsOpen && createdShare && !createdShare.shareOverlayWasClosed) {
      void navigate(pageLocation.pathname, {
        replace: true,
        state: buildCreatedInvoiceHistoryState({ ...createdShare, shareOverlayWasClosed: true }),
      })
    }
  }

  return (
    <InvoiceMakerViewContext
      value={{
        viewerMadeThisInvoice: createdShare !== null || accountOwnsResource,
        reopenCreatorShare: createdShare ? () => setShareOverlayIsOpen(true) : null,
      }}
    >
      {children}
      {createdShare ? (
        <CreatorShareOverlay
          createdInvoiceShare={createdShare}
          isOpen={shareOverlayIsOpen}
          onOpenChange={changeShareOverlayOpen}
          onMakeAnother={() => void navigate(createdShare.madeOnPath, { state: buildMakeAnotherInvoiceHistoryState(createdShare) })}
        />
      ) : null}
    </InvoiceMakerViewContext>
  )
}
