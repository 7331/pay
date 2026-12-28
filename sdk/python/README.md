# pay-7331 Python SDK

A small client for the [pay-7331 API](https://pay.7331.org/docs): make an invoice for an order, send the customer to
its page, and get a verified webhook when it is paid. Blocking (`PayClient`) and asyncio (`AsyncPayClient`), on
[httpx](https://www.python-httpx.org/) and [pydantic v2](https://docs.pydantic.dev/). Python 3.10+.

It is not on PyPI. Install it from the repository:

```sh
pip install "pay-7331 @ git+https://github.com/7331/pay-7331.git#subdirectory=sdk/python"
# or, in a uv project
uv add "pay-7331 @ git+https://github.com/7331/pay-7331.git#subdirectory=sdk/python"
```

Pin a commit by putting `@<commit>` before the `#` (pip's
[VCS support](https://pip.pypa.io/en/stable/topics/vcs-support/); uv takes the same URL,
[Git dependencies](https://docs.astral.sh/uv/concepts/projects/dependencies/)).

## Quickstart

Make an API token in Settings (it asks for your passkey and shows the token once). Keep it in your secret store and
pass it in, as a `str` or a pydantic `SecretStr`: the SDK reads no environment variable.

```python
from pay_7331.client import PayClient
from pay_7331.invoices.invoice_checker import InvoiceChecker

PAY_API_TOKEN = "pay_tok_..."

with PayClient(PAY_API_TOKEN) as pay:
    invoice = pay.invoices.create(price={"amount": "5", "currency": "USD"}, order_id="order-1042")
    print(invoice.url)  # send the customer here

    invoice = pay.invoices.get(invoice.id)
    if InvoiceChecker().is_paid(invoice):
        ...  # fulfil order-1042
```

With asyncio every call has the same name and arguments:

```python
import asyncio

from pay_7331.async_client import AsyncPayClient

PAY_API_TOKEN = "pay_tok_..."


async def create_checkout() -> str:
    async with AsyncPayClient(PAY_API_TOKEN) as pay:
        invoice = await pay.invoices.create(price={"amount": "5", "currency": "USD"}, order_id="order-1042")
        return invoice.url


print(asyncio.run(create_checkout()))
```

The sandbox has testnets and its own accounts and tokens: `PayClient(token, base_url=SANDBOX_BASE_URL)`, with
`SANDBOX_BASE_URL` from `pay_7331.transport.api_protocol`. The answers' types are in `pay_7331.models` and
`pay_7331.enums`.

## Webhooks

Set your webhook URL in Settings and keep its `whsec_...` secret like the token. One call checks a delivery's
signature and timestamp and returns its event. A plain
[aiohttp](https://docs.aiohttp.org/en/stable/web_quickstart.html) server:

```python
from aiohttp import web

from pay_7331.webhook_verifier import WebhookVerifier

webhook_verifier = WebhookVerifier("whsec_...")
processed_event_ids: set[str] = set()  # use your database: a retry has the same id


async def receive_pay_webhook(request: web.Request) -> web.Response:
    try:
        event = webhook_verifier.verify(await request.read(), headers=request.headers, accept_tests=True)
    except ValueError:
        return web.Response(status=400)
    if event.is_test or event.id in processed_event_ids:
        return web.Response(status=204)
    processed_event_ids.add(event.id)
    if event.type in {"invoice.paid", "invoice.overpaid"} and event.invoice is not None:
        ...  # queue fulfilment of event.invoice.order_id
    return web.Response(status=204)


application = web.Application()
application.add_routes([web.post("/pay-events", receive_pay_webhook)])
web.run_app(application, port=8080)
```

- **Tests look real.** "Send test event" in Settings signs a paid invoice that does not exist. `accept_tests` has no
  default so that you decide: with `False` a test is a `ValueError`, with `True` you check
  `event.is_test`, as above.
- Pass the body exactly as received: JSON parsed and written again does not match its signature.
- Deliveries can repeat and arrive out of order. Store `event.id` with the work it starts, and answer 2xx quickly.
- `event.invoice` is set on `invoice.*`, `refund.*` and `schedule.*` events. `deposit_address.*` events have
  `event.deposit_address` and `event.payment` or `event.sweep`. Each is as it stood when the event happened;
  `pay.invoices.get(event.invoice.id)` reads it as it is now.
- Deliveries follow
  [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md). One
  more than 5 minutes from now is refused (`tolerance_seconds`), so keep the server's clock in sync.

`pay.events.iterate()` lists the same events, newest first, for what your webhook missed.

## What it covers

Every route an API token may call, plus the networks and rates:

| Group | Calls |
| --- | --- |
| `pay.invoices` | `create`, `get`, `find_by_order_id`, `list`, `iterate`, `cancel`, `accept_partial_payment`, `export_csv` |
| `pay.payment_links` | `create`, `get`, `list`, `iterate`, `list_invoices`, `iterate_invoices`, `close` |
| `pay.deposit_addresses` | `create`, `get`, `list`, `iterate` |
| `pay.schedules` | `create`, `get`, `list`, `iterate`, `list_invoices`, `iterate_invoices`, `pause`, `resume`, `cancel` |
| `pay.events` | `list`, `iterate` |
| `pay.chains`, `pay.rates` | `list` |

Refunding a payer is not here: the API takes it only from a signed-in browser, never from an API token.

- **Leave out what you do not need.** The API then uses your account's settings. An invoice for two networks, one with
  your own choice of coins and one with its default coins:

  ```python
  pay.invoices.create(
      price={"amount": "5", "currency": "USD"},
      order_id="order-1042",
      accepted_assets={"polygon": ["USDC", "POL"], "arbitrum": None},
  )
  ```

- **Lists.** `list` answers one page, with `items` and `next_cursor`. `iterate` yields everything, one request a page.
- **Amounts** are `str`, `Decimal` or `int` going out and `Decimal` coming back. A float is a `TypeError`.
- **Statuses** are enums that are also strings: `invoice.status == InvoiceStatus.PAID` and `invoice.status == "paid"`
  are the same test. A status the API adds later arrives as a plain string.
- **`InvoiceChecker`** answers `is_paid(invoice)` (fulfil the order), `is_payable(invoice)` (the customer can still pay
  at `invoice.url` and no payment is on its way; it goes by this machine's clock) and `is_cancellable(invoice)`.
- **The CSV export** is streamed, never held in memory:

  ```python
  with PayClient(PAY_API_TOKEN) as pay, open("invoices.csv", "wb") as csv_file:
      csv_file.writelines(pay.invoices.export_csv(status="paid"))
  ```

## Errors

The SDK has no error classes of its own:

| What happened | What is raised |
| --- | --- |
| The API answered an error | `httpx.HTTPStatusError` |
| No answer: a timeout, no connection | another `httpx.HTTPError`, such as `httpx.ConnectTimeout` |
| An answer or a signed webhook this release cannot read | pydantic's `ValidationError` |
| A webhook that does not check out | `ValueError` |

An error answer is a code to branch on. 400 and 404 are about the request, 401 about the token, 429 about limits (its
`Retry-After` header says how many seconds to wait) and 503 about something that is down:

```python
import httpx

try:
    pay.invoices.cancel(invoice.id)
except httpx.HTTPStatusError as error:
    if error.response.status_code != 400 or error.response.json()["detail"] != "invoice_has_payment":
        raise
    ...  # the customer paid in the meantime
```

After a timeout the request may still have reached the API. No error holds the token: the SDK takes it off the request
once it is sent, and drops the lower-level errors that saw it.

**Nothing is retried for you.** Reads are safe to repeat. So is `pay.invoices.create` with an `order_id` and
`pay.deposit_addresses.create`, which answer the one already made. A schedule with an `order_id_prefix` is not made
twice either: the second create is a 400
`order_id_prefix_used_by_schedule`. A repeated `pay.payment_links.create` makes a second link.

## Your own httpx client

For a proxy, a certificate or shared connections, pass your own `httpx.Client` (or `httpx.AsyncClient`):

```python
import httpx

with httpx.Client(proxy="http://proxy.example:3128", timeout=20) as http_client:
    pay = PayClient(PAY_API_TOKEN, http_client=http_client)
    print(pay.rates.list().items)
```

It keeps its own timeouts, unless you give `PayClient` a `timeout`, and the SDK never closes it. The SDK's own client
waits 30 seconds, because creating an invoice prices every offered network and can take a few.

## Development

```sh
cd sdk/python
uv sync
uv run ruff format --check . && uv run ruff check . && uv run ty check
```

There are no unit tests. `e2e/python_sdk_flow.py` runs the SDK against a real pay-7331 fork stack:

```sh
uv run --project backend --with-editable sdk/python python e2e/python_sdk_flow.py
```
