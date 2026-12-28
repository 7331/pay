import { createDepositAddressExample, listDepositAddressesExample, readDepositAddressExample } from "@/pages/developer_docs/developer_docs_examples"
import { createDepositAddressResponse, listDepositAddressesResponse, readDepositAddressResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationFold, DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function CustomerAddressesSection() {
  return (
    <>
      <p>A permanent address for one customer, for example to top up a balance. The same customer and network always get the same address.</p>
      <DocumentationRequest example={createDepositAddressExample} response={createDepositAddressResponse} />
      <p>Credit each payment once, by its <code>id</code>:</p>
      <DocumentationRequest example={readDepositAddressExample} response={readDepositAddressResponse} />
      <p>Or wait for the <code>deposit_address.payment_received</code> <a href="#webhooks">event</a>. Payments show up about a minute after they are final, or within 20 minutes on an address that hasn’t been used for a day.</p>
      <DocumentationFold title="List your customers’ addresses">
        <DocumentationRequest example={listDepositAddressesExample} response={listDepositAddressesResponse} />
      </DocumentationFold>
    </>
  )
}
