// Opens the share overlay for the tab that made the invoice or quantity link and gives its top bar the way back to it;
// tells the screens when the viewer made it (that tab, or the signed-in account that owns it). Closing the overlay is
// written into the history entry, so a reload shows the payer view with the share icon, not the overlay again.
import { Copy, Plus, Share } from "lucide-react"
import { QRCodeSVG } from "qrcode.react"
import { type ReactNode, useEffect, useState } from "react"
import { useLocation, useNavigate } from "react-router"

import { OneLineLinkText } from "@/components/one_line_link_text"
import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer"
import { useAccountSession } from "@/hooks/use_account_session"
import { type CreatedInvoiceShare, readCreatedInvoiceShare } from "@/hooks/use_created_invoice_share"
import { useLinkSharing } from "@/hooks/use_link_sharing"
import { useScreenIsWide } from "@/hooks/use_media_query"
import { shortenHexString } from "@/lib/amount_formatting"
import { fetchApiJson, findApiError } from "@/lib/api_client"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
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
        state: { createdInvoiceShare: { ...createdShare, shareOverlayWasClosed: true } },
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
          onMakeAnother={() => {
            const { madeOnPath, madeByUsername, receiverAddress } = createdShare
            void navigate(madeOnPath, { state: { receiverAddressForNextInvoice: receiverAddress, madeByUsername } })
          }}
        />
      ) : null}
    </InvoiceMakerViewContext>
  )
}

// The creator's share overlay over the invoice they just made: its link as a QR and as text, "Share link", "Make another"
// and "Done". A bottom Drawer on a phone, a Dialog from 768 px. Both are modal, so nothing on the payer page under it
// takes a tap while it is open: the one-way coin choice stays untouched.
const shareOverlayTitle = "Your link is ready"
// Coins named on the receiver line before the rest become "+N".
const coinsNamedOnReceiverLine = 3

// "To 0x6244…53Db · POL, USDC, USDT": where the money goes and in what, so a wrong paste or a missed coin is caught
// before the link goes out.
function ReceiverAndCoinsLine({ receiverAddress, acceptedSymbols }: { receiverAddress: string; acceptedSymbols: string[] }) {
  if (!receiverAddress) return null
  const namedSymbols = acceptedSymbols.slice(0, coinsNamedOnReceiverLine)
  const unnamedCoinCount = acceptedSymbols.length - namedSymbols.length
  return (
    <p id="share_receiver_line" className="text-sm text-muted-foreground">
      To <span className="font-mono text-foreground" title={receiverAddress}>{shortenHexString(receiverAddress, 4)}</span>
      {namedSymbols.length > 0 ? ` · ${namedSymbols.join(", ")}${unnamedCoinCount > 0 ? ` +${unnamedCoinCount}` : ""}` : null}
    </p>
  )
}

function CreatorShareOverlay({
  createdInvoiceShare,
  isOpen,
  onOpenChange,
  onMakeAnother,
}: {
  createdInvoiceShare: CreatedInvoiceShare
  isOpen: boolean
  onOpenChange(isOpen: boolean): void
  onMakeAnother(): void
}) {
  const screenIsWide = useScreenIsWide()
  const descriptionContent = (
    <>
      <span className="font-medium text-foreground tabular-nums">{createdInvoiceShare.amountText}</span>
      {createdInvoiceShare.noteText ? ` · ${createdInvoiceShare.noteText}` : null}
    </>
  )
  const receiverAndCoinsLine = (
    <ReceiverAndCoinsLine
      receiverAddress={createdInvoiceShare.receiverAddress}
      acceptedSymbols={createdInvoiceShare.acceptedSymbols}
    />
  )
  const shareContents = (
    <CreatorShareContents createdInvoiceShare={createdInvoiceShare} onDone={() => onOpenChange(false)} onMakeAnother={onMakeAnother} />
  )

  if (screenIsWide) {
    return (
      <Dialog open={isOpen} onOpenChange={onOpenChange}>
        <DialogContent data-testid="creator_share_overlay" className="sm:max-w-[400px]">
          <DialogHeader className="text-center">
            <DialogTitle className="text-xl font-semibold tracking-tight">{shareOverlayTitle}</DialogTitle>
            <DialogDescription className="line-clamp-1 text-[15px]">{descriptionContent}</DialogDescription>
            {receiverAndCoinsLine}
          </DialogHeader>
          {shareContents}
        </DialogContent>
      </Dialog>
    )
  }
  return (
    <Drawer open={isOpen} onOpenChange={onOpenChange}>
      <DrawerContent data-testid="creator_share_overlay">
        <div className="mx-auto flex w-full max-w-[440px] flex-col overflow-y-auto px-5 pb-[max(env(safe-area-inset-bottom),1.25rem)]">
          <DrawerHeader className="px-0 pt-3 pb-4">
            <DrawerTitle className="text-xl font-semibold tracking-tight">{shareOverlayTitle}</DrawerTitle>
            <DrawerDescription className="line-clamp-1 text-[15px]">{descriptionContent}</DrawerDescription>
            {receiverAndCoinsLine}
          </DrawerHeader>
          {shareContents}
        </div>
      </DrawerContent>
    </Drawer>
  )
}

function CreatorShareContents({
  createdInvoiceShare,
  onDone,
  onMakeAnother,
}: {
  createdInvoiceShare: CreatedInvoiceShare
  onDone(): void
  onMakeAnother(): void
}) {
  const { linkUrl, amountText } = createdInvoiceShare
  const { browserCanShare, copyFeedback, shareLink } = useLinkSharing({ linkUrl, amountText })
  const shareButtonText = browserCanShare ? "Share link" : "Copy link"

  return (
    <div className="flex min-w-0 flex-col">
      <TapToCopyButton
        textToCopy={linkUrl}
        accessibleLabel={`Copy the invoice link ${linkUrl}`}
        id="copy_link_button"
        className="flex w-full min-w-0 flex-col items-center gap-3 rounded-3xl border bg-card p-4"
      >
        {/* No entrance motion on the QR beyond the sheet's own: it must scan the moment it shows. */}
        <span id="invoice_link_qr" className="rounded-2xl bg-white p-3">
          <QRCodeSVG value={linkUrl} size={168} level="M" marginSize={0} title={`QR code for ${linkUrl}`} />
        </span>
        <OneLineLinkText linkUrl={linkUrl} id="invoice_link_text" className="justify-center" />
      </TapToCopyButton>
      <div className="mt-7 flex flex-col gap-2">
        <Button id="share_link_button" className={cn(primaryActionButtonClassName, "w-full")} onClick={() => void shareLink()}>
          {browserCanShare ? <Share /> : <Copy />}{" "}
          {copyFeedback === "copied" ? "Link copied" : copyFeedback === "copy_failed" ? "Couldn't copy" : shareButtonText}
        </Button>
        <div className="grid grid-cols-2 gap-2">
          <Button id="make_another_invoice_button" variant="outline" className={cn(touchTargetButtonClassName, "w-full")} onClick={onMakeAnother}>
            <Plus /> Make another
          </Button>
          <Button id="close_share_overlay_button" variant="secondary" className={cn(touchTargetButtonClassName, "w-full")} onClick={onDone}>
            Done
          </Button>
        </div>
      </div>
    </div>
  )
}

// Whether the signed-in account made the invoice or payment link a payer page shows: the account's own route answers
// only its owner, and 404 anyone else.
const notTheOwnerStatuses = new Set([400, 401, 404])

// `resourcePath` null asks nothing (the tab that made it already knows).
function useAccountOwnsResource(resourcePath: string | null): boolean {
  const { accountSession } = useAccountSession()
  const username = accountSession?.username ?? null
  const ownershipKey = username !== null && resourcePath !== null ? `${username} ${resourcePath}` : null
  const [ownedKey, setOwnedKey] = useState<string | null>(null)

  useEffect(() => {
    if (ownershipKey === null || resourcePath === null) return
    let isCurrent = true
    fetchApiJson<unknown>(resourcePath).then(
      () => isCurrent && setOwnedKey(ownershipKey),
      (failure: unknown) => {
        // The page stays the payer's view, which works for the maker too.
        if (!notTheOwnerStatuses.has(findApiError(failure)?.httpStatus ?? 0)) console.error("Couldn't tell whether this account made the page's link.", failure)
      },
    )
    return () => {
      isCurrent = false
    }
  }, [ownershipKey, resourcePath])

  return ownershipKey !== null && ownedKey === ownershipKey
}
