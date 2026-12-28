export function SandboxSection() {
  return (
    <>
      <p>The same app with free test coins. You need a separate account and token here. We keep no backups.</p>
      <ul className="list-disc space-y-2 pl-5">
        <li><a href="https://faucet.circle.com/">Get test USDC</a></li>
        <li><a href="https://faucet.polygon.technology/">Get test POL</a> (pick Amoy)</li>
        <li><a href="https://docs.arbitrum.io/for-devs/dev-tools-and-resources/chain-info">Get test ETH</a> (Arbitrum Sepolia)</li>
      </ul>
    </>
  )
}
