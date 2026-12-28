# pay-7331

Take crypto payments straight to your own wallet: https://pay.7331.org

- **Use it:** [docs](https://pay.7331.org/docs) and the [Python SDK](sdk/python/README.md)
- **Try it with test coins:** https://pay-sandbox.7331.org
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

This doesn't make invoices yet: a network needs its contract first (`PAY_FACTORY_ADDRESS_<CHAIN>`). To see real payments
on a local copy of Polygon, install [Foundry](https://getfoundry.sh/) and [uv](https://docs.astral.sh/uv/) and run:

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
| `xmr-scanner/` | Monero scanner |
| `sdk/python/` | Python SDK |
| `e2e/` | End-to-end tests |
| `deploy/` | Production and sandbox |

[PLAN.md](PLAN.md) has the full design. To report a security problem, see [SECURITY.md](SECURITY.md).
