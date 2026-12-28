import { DocumentationFold, DocumentationReference, ReferenceEntry } from "@/pages/developer_docs/documentation_blocks"

export function PaymentStatusSection() {
  return (
    <>
      <p>Fulfil on <code>paid</code> and <code>overpaid</code>. Never trust a redirect or a transaction hash.</p>
      <DocumentationReference>
        <ReferenceEntry name="awaiting_asset">No coin picked yet.</ReferenceEntry>
        <ReferenceEntry name="awaiting_payment">Waiting for the money.</ReferenceEntry>
        <ReferenceEntry name="confirming">Payment seen, not final yet. Seconds on Polygon, about 20 minutes on Arbitrum.</ReferenceEntry>
        <ReferenceEntry name="underpaid">Too little arrived. Your customer can send the rest.</ReferenceEntry>
        <ReferenceEntry name="paid">Done.</ReferenceEntry>
        <ReferenceEntry name="overpaid">Done, with more than you asked for.</ReferenceEntry>
        <ReferenceEntry name="expired">Nobody paid in time.</ReferenceEntry>
        <ReferenceEntry name="cancelled">You cancelled it.</ReferenceEntry>
      </DocumentationReference>
      <DocumentationFold title="Late money, extra money and wrong coins">
        <p>It all goes to your payout address, and any refund is up to you. Late money sets <code>has_late_payment</code>. Wrong coins are listed in <code>stray_payments</code>. Neither makes an invoice paid.</p>
      </DocumentationFold>
    </>
  )
}
