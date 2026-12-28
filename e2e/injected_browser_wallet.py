"""A minimal EIP-1193 wallet for the browser e2e pages."""

from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from fork_chain_client import ForkChainClient
from json_documents import JSONDocuments
from playwright.async_api import BrowserContext

WALLET_BRIDGE_FUNCTION_NAME = "pay_e2e_wallet_request"
# The page's `window.ethereum`: every request goes to Python, which answers {"result"} or {"error": {code, message}}.
INJECTED_WALLET_SCRIPT = f"""
(() => {{
  window.ethereum = {{
    isPayE2eWallet: true,
    async request({{ method, params = [] }}) {{
      const reply = JSON.parse(await window.{WALLET_BRIDGE_FUNCTION_NAME}(JSON.stringify({{ method, params }})));
      if (reply.error) {{
        const wallet_error = new Error(reply.error.message);
        wallet_error.code = reply.error.code;
        throw wallet_error;
      }}
      return reply.result;
    }},
    on() {{}},
    removeListener() {{}},
  }};
}})();
"""


class InjectedBrowserWallet:
    """Answers the page's EIP-1193 requests for one local key on one fork."""

    def __init__(
        self,
        chain: ForkChainClient,
        *,
        account: LocalAccount,
        fixed_gas: int | None = None,
        redirect_native_sends_to: str | None = None,
    ) -> None:
        self.chain = chain
        self.account = account
        # Misbehaviours a real wallet can show, for the send lock: a fixed gas limit (a token transfer the payer can't
        # cover then reverts on chain instead of failing the estimate) and a native send that lands elsewhere.
        self.fixed_gas = fixed_gas
        self.redirect_native_sends_to = redirect_native_sends_to
        self.sent_transaction_hashes: list[str] = []
        self.signed_messages: list[str] = []
        self.requested_methods: list[str] = []
        self.documents = JSONDocuments()

    async def install(self, browser_context: BrowserContext) -> None:
        """Make it the `window.ethereum` of every page the context opens from now on."""
        await browser_context.expose_function(WALLET_BRIDGE_FUNCTION_NAME, self.handle_page_request)
        await browser_context.add_init_script(INJECTED_WALLET_SCRIPT)

    async def handle_page_request(self, request_json: str) -> str:
        request = self.documents.parse_object(request_json)
        method = str(request["method"])
        self.requested_methods.append(method)
        try:
            answer = await self.answer_request(method, request=request)
        # Broad on purpose: anything else would hang the page's promise; it gets a wallet error instead.
        except Exception as error:  # noqa: BLE001
            answer = self.build_error(f"{type(error).__name__}: {error}", code=-32603)
        return self.documents.format_line(answer)

    async def answer_request(self, method: str, *, request: dict[str, object]) -> dict[str, object]:
        """``{"result": ...}``, or ``{"error": {code, message}}`` for what a wallet refuses."""
        network = self.chain.network
        match method:
            case "eth_requestAccounts" | "eth_accounts":
                return {"result": [self.account.address]}
            case "eth_chainId":
                return {"result": hex(network.chain_id)}
            case "wallet_switchEthereumChain":
                requested_chain = self.documents.read_object(request, "params", 0)
                requested_chain_id = int(str(requested_chain["chainId"]), 16)
                if requested_chain_id != network.chain_id:
                    return self.build_error(f"unknown chain {requested_chain_id}", code=4902)
                return {"result": None}
            case "eth_sendTransaction":
                return await self.send_page_transaction(self.documents.read_object(request, "params", 0))
            case "personal_sign":
                return self.sign_page_message(
                    str(self.documents.read_value(request, "params", 0)),
                    signing_address=str(self.documents.read_value(request, "params", 1)),
                )
        reply = await self.chain.call_raw(method, params=self.documents.read_list(request.get("params") or []))
        if "error" in reply:
            error = self.documents.read_object(reply, "error")
            return self.build_error(str(error.get("message")), code=int(str(error.get("code", -32603))))
        return {"result": reply["result"]}

    async def send_page_transaction(self, transaction: dict[str, object]) -> dict[str, object]:
        if not self.is_own_address(str(transaction["from"])):
            return self.build_foreign_address_error(str(transaction["from"]))
        data = str(transaction.get("data", "0x"))
        recipient = str(transaction["to"])
        if self.redirect_native_sends_to and data == "0x":
            recipient = self.redirect_native_sends_to
        transaction_hash = await self.chain.send_transaction(
            sender=self.account.address,
            to=recipient,
            value_wei=int(str(transaction.get("value", "0x0")), 16),
            data=data,
            gas=self.fixed_gas,
        )
        self.sent_transaction_hashes.append(transaction_hash)
        return {"result": transaction_hash}

    def sign_page_message(self, message_hex: str, *, signing_address: str) -> dict[str, object]:
        if not self.is_own_address(signing_address):
            return self.build_foreign_address_error(signing_address)
        message_text = bytes.fromhex(message_hex.removeprefix("0x")).decode()
        self.signed_messages.append(message_text)
        signature = self.account.sign_message(encode_defunct(hexstr=message_hex)).signature
        return {"result": "0x" + signature.hex().removeprefix("0x")}

    def is_own_address(self, address: str) -> bool:
        return address.lower() == self.account.address.lower()

    def build_foreign_address_error(self, address: str) -> dict[str, object]:
        return self.build_error(f"{address} is not this wallet's account", code=4100)

    def build_error(self, message: str, *, code: int) -> dict[str, object]:
        return {"error": {"code": code, "message": message}}
