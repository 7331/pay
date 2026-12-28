class AddressTopicEncoder:
    """An address as an indexed event topic, 32 bytes of lower case hex: what ``eth_getLogs`` filters on and a receipt's
    Transfer log carries."""

    def encode_address_topic(self, address: str) -> str:
        return "0x" + "0" * 24 + address.lower().removeprefix("0x")
