import { listRatesExample } from "@/pages/developer_docs/developer_docs_examples"
import { listRatesResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function ExchangeRatesSection() {
  return (
    <>
      <p>Each coin’s price in USD and EUR, at most 40 seconds old. A price is null while we have none.</p>
      <DocumentationRequest example={listRatesExample} response={listRatesResponse} />
    </>
  )
}
