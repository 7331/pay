import { Link } from "react-router"

import { deploymentIsSandbox } from "@/lib/deployment_mode"
import { createInvoiceExample, installSdkExample, readInvoiceExample } from "@/pages/developer_docs/developer_docs_examples"
import { createInvoiceResponse, readInvoiceResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationCodeBlock, DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function QuickstartSection() {
  return (
    <>
      <p>Set your payout address and make an API token in <Link to="/settings">Settings</Link>. Keep the token on your server.</p>
      {deploymentIsSandbox && <p>This is the <a href="#sandbox">sandbox</a>, so no real money moves.</p>}
      <DocumentationCodeBlock title="Install the Python SDK" code={installSdkExample} />
      <h3>1. Create an invoice</h3>
      <DocumentationRequest example={createInvoiceExample} response={createInvoiceResponse} />
      <h3>2. Send your customer the <code>url</code></h3>
      <p>They pick a coin and pay there.</p>
      <h3>3. Check that it’s paid</h3>
      <DocumentationRequest example={readInvoiceExample} response={readInvoiceResponse} />
      <p>Without the SDK, check that <code>status</code> is <code>paid</code> or <code>overpaid</code>.</p>
    </>
  )
}
