import hashlib
import ipaddress

# One subscriber usually holds a whole IPv6 /64, so per-IP limits count the /64 (2026-10-09).
IPV6_SUBSCRIBER_PREFIX_LENGTH = 64
# A /48 holds 65,536 /64s, so the /64 limits alone would let one holder of a /48 multiply them; a coarser /48 bucket
# sits on top of them (IPv4 has none). A /48 is often not one subscriber, though: RFC 6177 section 2 drops the
# /48-per-site default, and a provider that gives each household a /56 (RIPE-690 section 4.2.2) or each phone a /64
# (section 4.2.4) puts up to 256 unrelated households or 65,536 phones in one /48. So the /48 limits sit well above
# the /64's and are env-tunable (PAY_MAXIMUM_OPEN_INVOICES_PER_IPV6_48, PAY_PUBLIC_WRITES_PER_MINUTE_PER_IPV6_48).
IPV6_SITE_PREFIX_LENGTH = 48


class ClientNetworkHasher:
    """The salted hash of the network a client sits in, which the rate limits, the open-invoice cap and the screening
    cache count and store; the IP itself is never stored.

    No FastAPI here: the watcher's import chain reaches it through the invoice creation limits.
    """

    def parse_ip_address(self, client_ip_address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
        """None for anything that is no IP address; an IPv4 address written as IPv6 is its IPv4 one."""
        try:
            address = ipaddress.ip_address(client_ip_address)
        except ValueError:
            return None
        match address:
            case ipaddress.IPv6Address(ipv4_mapped=ipaddress.IPv4Address() as ipv4_address):
                return ipv4_address
            case _:
                return address

    def hash_ipv6_network(self, address: ipaddress.IPv6Address, *, prefix_length: int, salt: str) -> str:
        return self.hash_network(str(ipaddress.ip_network(f"{address}/{prefix_length}", strict=False)), salt=salt)

    def hash_network(self, network: str, *, salt: str) -> str:
        return hashlib.sha256(f"{salt}:{network}".encode()).hexdigest()

    def hash_client_network(self, client_ip_address: str, *, salt: str) -> str:
        """The hash of an IPv4 address itself, of an IPv6 address's /64."""
        match self.parse_ip_address(client_ip_address):
            case ipaddress.IPv6Address() as address:
                return self.hash_ipv6_network(address, prefix_length=IPV6_SUBSCRIBER_PREFIX_LENGTH, salt=salt)
            case None:
                return self.hash_network(client_ip_address, salt=salt)
            case address:
                return self.hash_network(str(address), salt=salt)

    def hash_client_ipv6_48_network(self, client_ip_address: str, *, salt: str) -> str | None:
        """The hash of an IPv6 address's /48, counted on top of its /64; None for anything else."""
        match self.parse_ip_address(client_ip_address):
            case ipaddress.IPv6Address() as address:
                return self.hash_ipv6_network(address, prefix_length=IPV6_SITE_PREFIX_LENGTH, salt=salt)
            case _:
                return None
