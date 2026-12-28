# pay-7331 Python SDK

Python 3.10 or later. More examples: https://pay.7331.org/docs

```sh
pip install "pay-7331 @ git+https://github.com/7331/pay-7331.git#subdirectory=sdk/python"
```

## Get paid

Make an API token in [Settings](https://pay.7331.org/settings).

```python
from pay_7331.client import PayClient
from pay_7331.invoices.invoice_checker import InvoiceChecker

PAY_API_TOKEN = "pay_tok_..."

with PayClient(PAY_API_TOKEN) as pay:
    invoice = pay.invoices.create(price={"amount": "5", "currency": "USD"}, order_id="order-1042")
    print(invoice.url)  # send your customer here

    invoice = pay.invoices.get(invoice.id)
    if InvoiceChecker().is_paid(invoice):
        ...  # fulfil order-1042
```

## Async

The same calls, with `await`:

```python
import asyncio

from pay_7331.async_client import AsyncPayClient

PAY_API_TOKEN = "pay_tok_..."


async def create_invoice() -> str:
    async with AsyncPayClient(PAY_API_TOKEN) as pay:
        invoice = await pay.invoices.create(price={"amount": "5", "currency": "USD"}, order_id="order-1042")
        return invoice.url


print(asyncio.run(create_invoice()))
```

## Webhooks

Set your server's address in Settings and copy the secret. Then run this (`pip install aiohttp`):

```python
from aiohttp import web
from pay_7331.invoices.invoice_checker import InvoiceChecker
from pay_7331.webhook_verifier import WebhookVerifier

webhook_verifier = WebhookVerifier("whsec_...")


async def receive_pay_webhook(request: web.Request) -> web.Response:
    try:
        event = webhook_verifier.verify(await request.read(), headers=request.headers, accept_tests=True)
    except ValueError:  # not from us
        return web.Response(status=400)
    invoice = event.invoice
    if invoice and not event.is_test and InvoiceChecker().is_paid(invoice):
        ...  # fulfil invoice.order_id, once: an event can come twice
    return web.Response(status=204)


application = web.Application()
application.add_routes([web.post("/pay-events", receive_pay_webhook)])
web.run_app(application, port=8080)
```

## Errors

```python
import httpx
from pay_7331.client import PayClient

PAY_API_TOKEN = "pay_tok_..."
PAY_INVOICE_ID = "inv_..."

with PayClient(PAY_API_TOKEN) as pay:
    try:
        pay.invoices.cancel(PAY_INVOICE_ID)
    except httpx.HTTPStatusError as error:
        print(error.response.status_code, error.response.json()["detail"])  # 400 invoice_has_payment
    except httpx.HTTPError:
        ...  # no answer: it may still have worked, so read the invoice before you try again
```

We never retry for you. Creating an invoice again with the same `order_id` is safe.

## All calls

| | |
| --- | --- |
| `pay.invoices` | `create`, `get`, `find_by_order_id`, `list`, `iterate`, `cancel`, `accept_partial_payment`, `export_csv` |
| `pay.payment_links` | `create`, `get`, `list`, `iterate`, `list_invoices`, `iterate_invoices`, `close` |
| `pay.schedules` | `create`, `get`, `list`, `iterate`, `list_invoices`, `iterate_invoices`, `pause`, `resume`, `cancel` |
| `pay.deposit_addresses` | `create`, `get`, `list`, `iterate` |
| `pay.events` | `list`, `iterate` |
| `pay.chains`, `pay.rates` | `list` |

`list` gets one page, `iterate` gets everything. Amounts are text, `Decimal` or `int`, never `float`.

## Sandbox

```python
from pay_7331.client import PayClient
from pay_7331.transport.api_protocol import SANDBOX_BASE_URL

pay = PayClient("pay_tok_...", base_url=SANDBOX_BASE_URL)
```

## Working on the SDK

```sh
cd sdk/python
uv sync
uv run ruff format --check . && uv run ruff check . && uv run ty check
cd ../..
uv run --project backend --with-editable sdk/python python e2e/python_sdk_flow.py
```
