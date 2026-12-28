// "Get my money back" and the line under which it reports, on every screen whose invoice offers a refund.
import { Check, Copy, Undo2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useCopyFeedback } from "@/hooks/use_copy_feedback"
import { hasBrowserWallet } from "@/lib/browser_wallet"
import { primaryActionButtonClassName, touchTargetButtonClassName } from "@/lib/button_size_class_names"
import { cn } from "@/lib/class_names"
import { readPayerStrings } from "@/lib/payer_language"
import type { RefundRequest } from "@/pages/invoice_payment/refund_request_flow"

export function RefundMessageLine({ refundRequest: { message } }: { refundRequest: RefundRequest }) {
  if (!message) return null
  return (
    <p data-testid="invoice_refund_message" role="status" className={cn("text-center text-sm break-words", message.tone === "error" ? "text-destructive" : "text-muted-foreground")}>
      {message.text}
    </p>
  )
}

export function RefundRequestButton({
  invoiceUrl,
  refundRequest,
  variant,
}: {
  invoiceUrl: string
  refundRequest: RefundRequest
  variant: "default" | "secondary"
}) {
  const { copyFeedback, copyText } = useCopyFeedback()
  const payerStrings = readPayerStrings()
  const buttonClassName = cn(variant === "default" ? primaryActionButtonClassName : touchTargetButtonClassName, "w-full")

  async function copyInvoiceLinkForWallet() {
    if (!(await copyText(invoiceUrl))) refundRequest.showMessage({ tone: "error", text: payerStrings.couldntCopyUseAddressBar })
  }

  // No wallet in this browser: say how to get to one (the wallet app's own browser) and hand over the link.
  if (!hasBrowserWallet()) {
    return (
      <>
        <p data-testid="invoice_refund_how_to" className="text-center text-sm text-muted-foreground">
          {payerStrings.refundHowToWithoutWallet}
        </p>
        <Button id="copy_refund_link_button" variant={variant} className={buttonClassName} onClick={() => void copyInvoiceLinkForWallet()}>
          {copyFeedback === "copied" ? <Check /> : <Copy />} {copyFeedback === "copied" ? payerStrings.linkCopied : payerStrings.copyLink}
        </Button>
      </>
    )
  }
  return (
    <Button id="refund_request_button" variant={variant} className={buttonClassName} disabled={refundRequest.isBusy} onClick={() => void refundRequest.requestRefund()}>
      {refundRequest.isBusy ? <Spinner /> : <Undo2 />}
      {refundRequest.isBusy ? payerStrings.waitingForWallet : payerStrings.getMyMoneyBack}
    </Button>
  )
}
