# pay-7331

Take crypto payments straight to your own wallet: https://pay.7331.org

- **Use it:** [docs](https://pay.7331.org/docs) and the [Python SDK](sdk/python/README.md)
- **Coins:** Polygon, Arbitrum One and Monero
- **Safe by design:** each invoice has its own address, and its contract can only pay the receiver

## Run it

You need Docker with Compose.

```sh
git clone --recurse-submodules https://github.com/7331/pay-7331.git
cd pay-7331
cp .env.example .env
chmod 600 .env
```

Set `POSTGRES_PASSWORD`, `PAY_INVOICE_SALT_SEED` (`openssl rand -hex 32`) and `PAY_IP_HASH_SALT` in `.env`. Then:

```sh
docker compose up -d --build --wait   # http://localhost:18080
docker compose down -v                # stop it and delete its data
```

No network is on yet, so nobody can make an invoice. Turn on the ones you want with `PAY_ENABLED_CHAINS` in `.env`, say
`polygon`, `arbitrum` or both. Each needs an operator key (`PAY_OPERATOR_PRIVATE_KEY_<CHAIN>`), and one without a contract
in `backend/chains.toml` needs `PAY_FACTORY_ADDRESS_<CHAIN>` too. Public nodes are set already, and
money counts once two of their providers agree. Your own node goes in `PAY_TRUSTED_RPC_URLS_<CHAIN>` and is believed
alone.

Before you take a network out of `PAY_ENABLED_CHAINS`, let its open invoices finish: nothing watches them after that. Its
old invoices stay readable. Each account can also turn a network off for itself in Settings, and open invoices then go on
as usual.

To see real payments on a local copy of Polygon, install [Foundry](https://getfoundry.sh/) and
[uv](https://docs.astral.sh/uv/) and run:

```sh
uv run --project backend playwright install chromium
uv run --project backend python e2e/polygon_fork_flow.py --keep-stack
```

## Work on it

```sh
uvx pre-commit install --hook-type pre-commit --hook-type pre-push
uvx pre-commit run --hook-stage pre-push --all-files   # every check
```

| | |
| --- | --- |
| `backend/` | API, chain watcher and command line |
| `frontend/` | Website |
| `contracts/` | Deposit contracts |
| `monero/` | Monero scanner, and a Monero node of your own |
| `sdk/python/` | Python SDK |
| `e2e/` | End-to-end tests |
| `deploy/` | Production server and its backups |

To report a security problem, see [SECURITY.md](SECURITY.md). The code is under the [MIT license](LICENSE).
