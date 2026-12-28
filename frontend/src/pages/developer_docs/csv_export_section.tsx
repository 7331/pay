import { exportInvoicesExample } from "@/pages/developer_docs/developer_docs_examples"
import { exportInvoicesResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function CSVExportSection() {
  return (
    <>
      <p>One row per invoice, then one per payment, payout and refund. Times are UTC.</p>
      <DocumentationRequest example={exportInvoicesExample} response={exportInvoicesResponse} />
    </>
  )
}
