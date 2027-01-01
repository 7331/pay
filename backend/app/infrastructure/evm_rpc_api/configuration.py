# Calls per aggregate3. 500 cold balance reads estimated 4.3M gas and 112 KB of call data on
# Polygon (2026-10-09): well under geth's default 50M eth_call gas cap and 5 MiB request body limit.
# constant: the watcher fills its budget of reads per tick with whole chunks of exactly this size
MULTICALL3_CHUNK_SIZE = 500
