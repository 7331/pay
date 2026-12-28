"""The batch file the Safe app's Transaction Builder loads.

Its format and checksum (checked 2026-10-13): https://github.com/safe-global/safe-react-apps/tree/development/apps/tx-builder,
``src/lib/checksum.ts``, ``src/typings/models.ts``.
"""

from datetime import UTC, datetime

from eth_utils import keccak
from pydantic import JsonValue
from pydantic_core import to_json

from app.infrastructure.safe_api.models import SafeCall
from app.payments.chains.models import EVMChainConfiguration

TRANSACTION_BUILDER_VERSION = "1.18.0"


class SafeBatchFileBuilder:
    """Builds the batch file the owner loads in the Safe app to sign the treasury's setup calls."""

    def build_batch(
        self, calls: list[SafeCall], *, chain: EVMChainConfiguration, safe_address: str
    ) -> dict[str, JsonValue]:
        """A batch file the Safe app's Transaction Builder loads, its ``meta.checksum`` as ``calculateChecksum`` makes it
        (keccak of the batch serialized with ``meta.name`` null)."""
        meta: dict[str, JsonValue] = {
            "name": f"pay-7331 treasury setup ({chain.name})",
            "description": "; ".join(call.description for call in calls),
            "txBuilderVersion": TRANSACTION_BUILDER_VERSION,
            "createdFromSafeAddress": safe_address,
            "createdFromOwnerAddress": "",
        }
        batch: dict[str, JsonValue] = {
            "version": "1.0",
            "chainId": str(chain.chain_id),
            "createdAt": int(datetime.now(UTC).timestamp() * 1000),
            "meta": meta,
            "transactions": [
                {"to": call.to, "value": str(call.value), "data": "0x" + call.data.hex()} for call in calls
            ],
        }
        checksum = "0x" + keccak(text=self.serialize_for_checksum({**batch, "meta": {**meta, "name": None}})).hex()
        return {**batch, "meta": {**meta, "checksum": checksum}}

    def serialize_for_checksum(self, value: JsonValue) -> str:
        """The Transaction Builder's ``serializeJSONObject``: an object as its sorted key list then each value followed
        by a comma, an array element by element, anything else as ``JSON.stringify``."""
        match value:
            case list():
                return "[" + ",".join(self.serialize_for_checksum(element) for element in value) + "]"
            case dict():
                keys = sorted(value)
                return (
                    "{"
                    + to_json(keys).decode()
                    + "".join(self.serialize_for_checksum(value[key]) + "," for key in keys)
                    + "}"
                )
            case _:
                return to_json(value).decode()
