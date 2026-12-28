import { deploymentIsSandbox } from "@/lib/deployment_mode"
import { chooseCoinsExample, choosePaymentOptionExample, listChainsExample } from "@/pages/developer_docs/developer_docs_examples"
import { choosePaymentOptionResponse, listChainsResponse } from "@/pages/developer_docs/developer_docs_responses"
import { DocumentationFold, DocumentationRequest } from "@/pages/developer_docs/documentation_blocks"

export function NetworksSection() {
  return (
    <>
      <p>Choose the coins your customer can pay with:</p>
      <DocumentationRequest example={chooseCoinsExample} />
      {!deploymentIsSandbox && <p>Monero (<code>monero</code>) can’t be mixed with other networks. Set your Monero wallet in Settings first.</p>}
      <div>
        <DocumentationFold title="List all networks and coins">
          <DocumentationRequest example={listChainsExample} response={listChainsResponse} />
        </DocumentationFold>
        <DocumentationFold title="Build your own payment page">
          <p>If the status is <code>awaiting_asset</code>, let your customer pick from <code>payment_options</code>, then send the pick. It can’t be changed.</p>
          <DocumentationRequest example={choosePaymentOptionExample} response={choosePaymentOptionResponse} />
          <p>Show <code>amount_due</code>, <code>deposit_address</code> and <code>expires_at</code> from the answer.</p>
        </DocumentationFold>
      </div>
    </>
  )
}
