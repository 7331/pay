"""What the live flows share: Polygon's units and the API they talk to."""

GWEI = 10**9
WEI_PER_POL = 10**18
NATIVE_TRANSFER_GAS = 21_000
TOKEN_DECIMALS = 6
# chains.toml key: the operator_nonces and outgoing_operations rows and the invoices' network.
CHAIN_KEY = "polygon"
API_URL = "http://api:8000/api/v1"
