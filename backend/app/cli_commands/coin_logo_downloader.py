from pathlib import Path

import httpx
import typer

from app.cli_commands.command_argument_reader import CommandArgumentReader
from app.payments.chains.models import EvmChainConfiguration

# Keyless Token Lists file per chain id (856 tokens on Polygon, 2026-10-11).
COINGECKO_TOKEN_LIST_URLS = {137: "https://tokens.coingecko.com/polygon-pos/all.json"}
# Where the frontend's build picks them up; the pages load `/static/coin_logos/<symbol lowercased>.png`.
COIN_LOGOS_DIRECTORY = Path(__file__).resolve().parents[3] / "frontend" / "public" / "coin_logos"
# Logos the token list cannot give as a PNG (checked 2026-10-11): the native coin has no token address (the list's
# WPOL entry shows the retired MATIC mark), USDT0's is a JPEG and WETH's a WebP. These are CoinGecko's images of the
# same coins (POL, Tether, WETH).
COIN_LOGO_URL_OVERRIDES = {
    "POL": "https://assets.coingecko.com/coins/images/32440/large/polygon.png",
    "USDT": "https://assets.coingecko.com/coins/images/325/large/Tether.png",
    "WETH": "https://assets.coingecko.com/coins/images/2518/large/weth.png",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
LOGO_DOWNLOAD_TIMEOUT = httpx.Timeout(30.0)


class CoinLogoDownloader:
    """Runs ``download-coin-logos``: writes each configured asset's logo into the frontend, by hand only."""

    def download_coin_logos(self, chain_key: str) -> None:
        match CommandArgumentReader().get_enabled_chain(chain_key):
            case EvmChainConfiguration() as chain:
                self.download_evm_coin_logos(chain)
            case _:
                raise typer.BadParameter(
                    f"{chain_key} is a Monero chain: it has no token list to fetch logos from", param_hint="--chain"
                )

    def download_evm_coin_logos(self, chain: EvmChainConfiguration) -> None:
        token_list_url = COINGECKO_TOKEN_LIST_URLS.get(chain.chain_id)
        if token_list_url is None:
            raise typer.BadParameter(f"no token list is known for chain id {chain.chain_id}", param_hint="--chain")
        with httpx.Client(timeout=LOGO_DOWNLOAD_TIMEOUT, follow_redirects=True) as http_client:
            token_list_response = http_client.get(token_list_url)
            token_list_response.raise_for_status()
            token_by_address = {
                str(token["address"]).lower(): token
                for token in token_list_response.json()["tokens"]
                if token.get("chainId") == chain.chain_id
            }
            COIN_LOGOS_DIRECTORY.mkdir(parents=True, exist_ok=True)
            for asset in chain.assets:
                token = token_by_address.get(asset.token_address.lower()) if asset.token_address is not None else None
                if asset.token_address is not None and token is None:
                    typer.echo(f"refused: {asset.symbol} {asset.token_address} is not in {token_list_url}", err=True)
                    raise typer.Exit(1)
                if token is not None and token.get("decimals") != asset.decimals:
                    typer.echo(
                        f"refused: {asset.symbol} has {token.get('decimals')} decimals in the token list, "
                        f"{asset.decimals} in chains.toml",
                        err=True,
                    )
                    raise typer.Exit(1)
                logo_url = COIN_LOGO_URL_OVERRIDES.get(asset.symbol) or (
                    str(token["logoURI"]).replace("/thumb/", "/large/") if token is not None else None
                )
                if logo_url is None:
                    typer.echo(
                        f"refused: no logo source for {asset.symbol}; add one to COIN_LOGO_URL_OVERRIDES", err=True
                    )
                    raise typer.Exit(1)
                logo_response = http_client.get(logo_url)
                logo_response.raise_for_status()
                if not logo_response.content.startswith(PNG_SIGNATURE):
                    typer.echo(
                        f"refused: {logo_url} is not a PNG; add a PNG source to COIN_LOGO_URL_OVERRIDES", err=True
                    )
                    raise typer.Exit(1)
                logo_path = COIN_LOGOS_DIRECTORY / f"{asset.symbol.lower()}.png"
                logo_path.write_bytes(logo_response.content)
                typer.echo(f"{asset.symbol}\t{len(logo_response.content)} bytes\t{logo_url}")
