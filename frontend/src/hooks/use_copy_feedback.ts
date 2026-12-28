// Copies text and says for a moment what became of it, for every button that copies.
import { useEffect, useRef, useState } from "react"

const feedbackMilliseconds = 1600

async function copyTextToClipboard(text: string): Promise<void> {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text)
    return
  }
  // Plain http (local testing): a hidden textarea and execCommand.
  const temporaryTextarea = document.createElement("textarea")
  temporaryTextarea.value = text
  temporaryTextarea.setAttribute("readonly", "")
  temporaryTextarea.style.position = "fixed"
  temporaryTextarea.style.opacity = "0"
  document.body.appendChild(temporaryTextarea)
  temporaryTextarea.select()
  const textWasCopied = document.execCommand("copy")
  temporaryTextarea.remove()
  if (!textWasCopied) throw new Error("The browser copied nothing.")
}

export function useCopyFeedback() {
  const [copyFeedback, setCopyFeedback] = useState<"" | "copied" | "copy_failed">("")
  const resetTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(resetTimer.current), [])

  async function copyText(text: string): Promise<boolean> {
    window.clearTimeout(resetTimer.current)
    const textWasCopied = await copyTextToClipboard(text).then(
      () => true,
      (copyError: unknown) => {
        console.warn("The browser didn't copy the text.", copyError)
        return false
      },
    )
    if (textWasCopied) vibrateBriefly()
    setCopyFeedback(textWasCopied ? "copied" : "copy_failed")
    resetTimer.current = window.setTimeout(() => setCopyFeedback(""), feedbackMilliseconds)
    return textWasCopied
  }

  return { copyFeedback, copyText }
}

// A short buzz on phones that have it (Android Chrome; iOS Safari has no Vibration API), nothing elsewhere
// (https://developer.mozilla.org/en-US/docs/Web/API/Navigator/vibrate).
function vibrateBriefly(): void {
  if (typeof navigator.vibrate === "function") navigator.vibrate(12)
}
