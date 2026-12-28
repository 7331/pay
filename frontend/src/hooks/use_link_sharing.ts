// A payment link's copy and share buttons: the Web Share API where the browser has it (phones), else a copy.
import { useCopyFeedback } from "@/hooks/use_copy_feedback"

export function useLinkSharing({ linkUrl, amountText }: { linkUrl: string; amountText: string }) {
  const { copyFeedback, copyText } = useCopyFeedback()
  const browserCanShare = typeof navigator.share === "function"

  async function shareLink(): Promise<void> {
    if (browserCanShare) {
      try {
        await navigator.share({ title: `Pay ${amountText}`, url: linkUrl })
        return
      } catch (shareError) {
        // The person closed the share sheet.
        if (shareError instanceof DOMException && shareError.name === "AbortError") return
        console.warn("The browser refused to share, so the link is copied.", shareError)
      }
    }
    await copyText(linkUrl)
  }

  const copyButtonText = { "": "Copy link", copied: "Copied", copy_failed: "Couldn't copy" }[copyFeedback]
  return { browserCanShare, copyFeedback, copyButtonText, copyLink: () => copyText(linkUrl), shareLink }
}
