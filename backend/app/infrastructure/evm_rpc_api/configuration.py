# ERC-20 Transfer(address indexed from, address indexed to, uint256 value): three topics. ERC-721's has four.
ERC20_TRANSFER_TOPIC_COUNT = 3
# Calls per aggregate3. 500 cold balance reads estimated 4.3M gas and 112 KB of call data on
# Polygon (2026-10-09): well under geth's default 50M eth_call gas cap and 5 MiB request body limit.
MULTICALL3_CHUNK_SIZE = 500
