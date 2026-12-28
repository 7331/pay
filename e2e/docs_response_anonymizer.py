"""Stand-ins for what is only one run's in the developer docs' example responses."""

from datetime import UTC, datetime
import re

from fork_chains import ForkChains

ANONYMOUS_BASE_TIME = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
TIME_PATTERN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z")
ADDRESS_PATTERN = re.compile(r"0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")
HASH_PATTERN = re.compile(r"0x[0-9a-fA-F]{64}(?![0-9a-fA-F])")
# Every random public id, and a test delivery's webhook-id, which is as random.
PUBLIC_ID_PATTERN = re.compile(r"\b(?:inv|lnk|sda|sdp|sch|evt|whd|tok|pk|test)_[1-9A-HJ-NP-Za-km-z]{22}\b")
BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class DocsResponseAnonymizer:
    """Replaces what only this run has with stable stand-ins, the same value for the same original everywhere: the
    fork's chain becomes ``polygon`` as production names it, the stack's URL ``https://pay.7331.org``, every address
    but the chains' token addresses a ``0x`` pattern, every hash, id and order id a fixed one, times shifted so the
    earliest is 2026-10-20 12:00 UTC (whole seconds)."""

    def __init__(
        self,
        *,
        chains: ForkChains,
        public_base_url: str,
        kept_addresses: set[str],
        earliest_time: datetime,
        order_ids: dict[str, str],
    ) -> None:
        self.chain_key = chains.primary.chain_key
        self.polygon_table = chains.tables["polygon"]
        self.public_base_url = public_base_url
        self.kept_addresses = {address.lower() for address in kept_addresses}
        self.earliest_time = earliest_time
        self.order_ids = order_ids
        self.replacements_by_kind: dict[str, dict[str, str]] = {"address": {}, "hash": {}, "public_id": {}}

    def stand_in(self, original: str, *, kind: str) -> str:
        """The n-th distinct value of a kind: ``0x0101...`` for the first address or hash, a base58 run for an id."""
        replacements = self.replacements_by_kind[kind]
        if original.lower() not in replacements:
            index = len(replacements) + 1
            if kind == "address":
                replacement = "0x" + f"{index:02x}" * 20
            elif kind == "hash":
                replacement = "0x" + f"{index:02x}" * 32
            else:
                prefix = original.split("_", 1)[0]
                replacement = f"{prefix}_" + "".join(BASE58_ALPHABET[(index * 7 + step) % 58] for step in range(22))
            replacements[original.lower()] = replacement
        return replacements[original.lower()]

    def shift_time(self, match: re.Match[str]) -> str:
        moment = datetime.fromisoformat(match.group(0))
        shifted = ANONYMOUS_BASE_TIME + (moment - self.earliest_time)
        return shifted.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    def anonymize_text(self, text: str) -> str:
        text = text.replace(self.public_base_url, "https://pay.7331.org")
        for original, replacement in self.order_ids.items():
            text = text.replace(original, replacement)
        text = HASH_PATTERN.sub(lambda match: self.stand_in(match.group(0), kind="hash"), text)
        text = ADDRESS_PATTERN.sub(
            lambda match: (
                match.group(0)
                if match.group(0).lower() in self.kept_addresses
                else self.stand_in(match.group(0), kind="address")
            ),
            text,
        )
        text = PUBLIC_ID_PATTERN.sub(
            lambda match: (
                match.group(0)
                if match.group(0).startswith(("inv_Test", "sda_Test", "sdp_Test", "sch_Test"))
                else self.stand_in(match.group(0), kind="public_id")
            ),
            text,
        )
        return TIME_PATTERN.sub(self.shift_time, text)

    def anonymize(self, value: object) -> object:
        match value:
            case dict():
                anonymized = {key: self.anonymize(item) for key, item in value.items()}
                if anonymized.get("id") == self.chain_key and "evm_chain_id" in anonymized:
                    anonymized.update(id="polygon", name=self.polygon_table["name"],
                                      expected_finality_seconds=self.polygon_table["expected_finality_seconds"])  # fmt: skip
                if anonymized.get("chain_id") == self.chain_key:
                    anonymized["chain_id"] = "polygon"
                # An invoice schedule's offered chains (PLAN.md section 18).
                match anonymized.get("accepted_assets"):
                    case dict() as accepted_assets:
                        anonymized["accepted_assets"] = {
                            "polygon" if chain_id == self.chain_key else chain_id: asset_symbols
                            for chain_id, asset_symbols in accepted_assets.items()
                        }
                return anonymized
            case list():
                return [self.anonymize(item) for item in value]
            case str():
                return self.anonymize_text(value).replace(f",{self.chain_key},", ",polygon,")
            case _:
                return value
