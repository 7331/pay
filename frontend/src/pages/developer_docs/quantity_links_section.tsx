import {
  closePaymentLinkExample,
  createPaymentLinkExample,
  listPaymentLinkInvoicesExample,
  listPaymentLinksExample,
  readPaymentLinkExample,
} from "@/pages/developer_docs/developer_docs_examples"
import { closePaymentLinkResponse, createPaymentLinkResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationFold, DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function QuantityLinksSection() {
  return (
    <>
      <p>One link for up to 1000 customers. Each gets their own invoice.</p>
      <DocumentationRequest example={createPaymentLinkExample} response={createPaymentLinkResponse} />
      <div>
        <DocumentationFold title="See how many paid">
          <DocumentationRequest example={readPaymentLinkExample} />
        </DocumentationFold>
        <DocumentationFold title="List a link’s invoices">
          <DocumentationRequest example={listPaymentLinkInvoicesExample} />
        </DocumentationFold>
        <DocumentationFold title="List your links">
          <DocumentationRequest example={listPaymentLinksExample} />
        </DocumentationFold>
        <DocumentationFold title="Close a link">
          <p>Invoices already made can still be paid.</p>
          <DocumentationRequest example={closePaymentLinkExample} response={closePaymentLinkResponse} />
        </DocumentationFold>
      </div>
    </>
  )
}
