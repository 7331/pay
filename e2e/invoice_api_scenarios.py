"""Fork e2e scenarios of ``polygon_fork_flow.py``: what the invoice routes answer."""

import secrets

from eth_account import Account
from fork_stack import ForkStack
from json_documents import JSONDocuments
from stack_accounts import DEV_ADDRESSES


class InvoiceAPIScenarios:
    """Replacing an expired order, and the shapes a client is most likely to get wrong."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.database = stack.database
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    async def scenario_refreshed_order_paid_and_late_money_on_the_old_deposit(self) -> dict[str, object]:
        """``replace_expired`` (2026-10-21): a live invoice comes back unchanged; once it expired, a new invoice with a new
        deposit replaces it for the order (``?order_id=`` finds the new one, the two point at each other) and is paid;
        POL sent afterwards to the old deposit is late money on the old invoice, swept to the destination, and the new
        invoice's amounts do not move. An order whose expired invoice got late money is answered 400
        ``invoice_not_replaceable``."""
        destination = Account.create().address
        payer = self.payer.address
        order_id = f"e2e-refresh-{secrets.token_hex(4)}"
        invoice_fields: dict[str, object] = {
            "destination_address": destination,
            "note": "e2e refresh",
            "lifetime_seconds": 300,
            "order_id": order_id,
        }
        old_invoice = await self.create_native_invoice(**invoice_fields)
        old_invoice_id = str(old_invoice["id"])
        live_refresh = await self.create_native_invoice(**invoice_fields, replace_expired=True)
        self.checks.require(
            live_refresh["id"] == old_invoice_id, message=f"refresh of a live invoice made {live_refresh['id']}"
        )
        await self.database.expire_invoice_now(invoice_id=old_invoice_id)
        new_invoice = await self.create_native_invoice(**invoice_fields, replace_expired=True)
        new_invoice_id = str(new_invoice["id"])
        self.checks.require(
            new_invoice_id != old_invoice_id and new_invoice["status"] == "awaiting_payment",
            message=f"refresh answered {new_invoice_id} {new_invoice['status']}",
        )
        self.checks.require(
            new_invoice["replaces_invoice_id"] == old_invoice_id and new_invoice["order_id"] == order_id,
            message=f"new invoice links {new_invoice['replaces_invoice_id']} {new_invoice['order_id']}",
        )
        self.checks.require(
            new_invoice["deposit_address"] != old_invoice["deposit_address"], message="the refresh kept the old deposit"
        )
        old_invoice = await self.api.read_invoice(old_invoice_id)
        self.checks.require(
            old_invoice["replaced_by_invoice_id"] == new_invoice_id and old_invoice["status"] == "expired",
            message=f"old invoice: {old_invoice['replaced_by_invoice_id']} {old_invoice['status']}",
        )
        found_reply = await self.http_client.get(
            f"{self.api.url}/invoices", params={"order_id": order_id}, headers=self.api.account_headers
        )
        found_invoice_ids = [item["id"] for item in found_reply.json()["items"]]
        self.checks.require(found_invoice_ids == [new_invoice_id], message=f"?order_id= found {found_invoice_ids}")
        repeated_refresh = await self.create_native_invoice(**invoice_fields, replace_expired=True)
        self.checks.require(
            repeated_refresh["id"] == new_invoice_id, message=f"a second refresh made {repeated_refresh['id']}"
        )
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer, to=str(new_invoice["deposit_address"]), value_wei=self.network.native_unit_wei
            )
        )
        new_invoice = await self.api.wait_for_invoice(
            new_invoice_id,
            description="the refreshed invoice paid and swept",
            condition=lambda current: current["status"] == "paid" and self.api.is_last_sweep_final(current),
        )
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer, to=str(old_invoice["deposit_address"]), value_wei=self.network.native_unit_wei
            )
        )
        old_invoice = await self.api.wait_for_invoice(
            old_invoice_id,
            description="late money on the old deposit swept",
            condition=lambda current: bool(current["has_late_payment"]) and self.api.is_last_sweep_final(current),
        )
        self.checks.require(
            old_invoice["status"] == "expired"
            and self.chain.to_base_units(str(old_invoice["amount_received"]), decimals=18) == 0,
            message=f"old invoice after late money: {old_invoice['status']} {old_invoice['amount_received']}",
        )
        new_invoice_after = await self.api.read_invoice(new_invoice_id)
        self.checks.require(
            new_invoice_after["amount_received"] == new_invoice["amount_received"] == new_invoice["amount_due"]
            and new_invoice_after["status"] == "paid"
            and not new_invoice_after["has_late_payment"],
            message=f"new invoice after the old one's late money: {new_invoice_after['amount_received']} "
            f"{new_invoice_after['status']} late={new_invoice_after['has_late_payment']}",
        )
        destination_balance = await self.chain.read_native_balance(destination)
        self.checks.require(
            destination_balance == 2 * self.network.native_unit_wei,
            message=f"destination holds {destination_balance} wei, expected 2 POL",
        )
        old_event_types = await self.database.wait_for_account_events(
            old_invoice_id, expected_types={"invoice.expired", "invoice.late_payment", "invoice.swept"}
        )
        paid_order_refresh = await self.create_native_invoice(**invoice_fields, replace_expired=True)
        self.checks.require(
            paid_order_refresh["id"] == new_invoice_id,
            message=f"refresh of a paid order made {paid_order_refresh['id']}",
        )
        late_order_fields = {**invoice_fields, "order_id": f"{order_id}-late"}
        late_invoice = await self.create_native_invoice(**late_order_fields)
        late_invoice_id = str(late_invoice["id"])
        await self.database.expire_invoice_now(invoice_id=late_invoice_id)
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer, to=str(late_invoice["deposit_address"]), value_wei=self.network.native_unit_wei
            )
        )
        await self.api.wait_for_invoice(
            late_invoice_id,
            description="late money flagged",
            condition=lambda current: bool(current["has_late_payment"]),
        )
        # Not ``create_invoice``, which raises on an error.
        error_reply = await self.http_client.post(
            f"{self.api.url}/invoices",
            json={
                "price": {"amount": "1", "currency": self.network.native_symbol},
                "accepted_assets": {self.network.chain_key: [self.network.native_symbol]},
                **late_order_fields,
                "replace_expired": True,
            },
            headers=self.api.account_headers,
        )
        self.checks.require(
            error_reply.status_code == 400 and error_reply.json()["detail"] == "invoice_not_replaceable",
            message=f"refresh after late money: {error_reply.status_code} {error_reply.text[:200]}",
        )
        return {"old_invoice_id": old_invoice_id, "new_invoice_id": new_invoice_id, "destination_wei": destination_balance,
                "old_invoice_events": old_event_types, "refresh_error": error_reply.json()["detail"]}  # fmt: skip

    async def create_native_invoice(self, **fields: object) -> dict[str, object]:
        """An invoice of 1 native coin; ``fields`` are the request's other fields by their own names."""
        native_symbol = self.network.native_symbol
        return await self.api.create_invoice(
            amount="1", currency=native_symbol, asset_symbols=[native_symbol], **fields
        )

    async def scenario_request_and_list_shapes(self) -> dict[str, object]:
        """What a client gets wrong most easily: an unpicked invoice's empty network and coin, paged lists, and a request
        field the API does not know."""
        invoice_id = await self.check_unpicked_invoice_names_no_network()
        link_summary = await self.check_payment_link_invoices_are_paged()
        unknown_fields = await self.check_unknown_request_fields_are_rejected(invoice_id=invoice_id)
        return {"invoice_id": invoice_id, **link_summary, "unknown_fields": unknown_fields}

    async def check_unpicked_invoice_names_no_network(self) -> str:
        """Two coins offered: no network, coin, deposit or amount until the pick, only the options in the maker's order;
        after it the invoice names what was picked and offers nothing more. Returns the invoice id."""
        invoice = await self.api.create_invoice(
            amount="5",
            currency="USD",
            asset_symbols=["USDC", self.network.native_symbol],
            destination_address=Account.create().address,
            note="e2e shapes",
        )
        invoice_id = str(invoice["id"])
        for view, unpicked in (("account", invoice), ("payer", await self.api.read_public_invoice(invoice_id))):
            self.checks.require(
                unpicked["status"] == "awaiting_asset", message=f"{view} view before the pick: {unpicked['status']}"
            )
            for field in ("chain", "asset", "deposit_address", "amount_due", "payment_uri"):
                self.checks.require(
                    unpicked[field] is None, message=f"{view} view before the pick: {field} is {unpicked[field]}"
                )
            offered_pairs = [
                (self.documents.read_value(option, "chain", "id"), self.documents.read_value(option, "asset", "symbol"))
                for option in self.documents.read_objects(unpicked, "payment_options")
            ]
            self.checks.require(
                offered_pairs
                == [(self.network.chain_key, "USDC"), (self.network.chain_key, self.network.native_symbol)],
                message=f"{view} view offers {offered_pairs}",
            )
            self.checks.require(
                unpicked["price"] == {"amount": "5.00", "currency": "USD"}
                and self.documents.read_value(unpicked, "estimated_value", "usd") == "5.00",
                message=f"{view} view: price {unpicked['price']}, worth {unpicked['estimated_value']}",
            )
        pick_reply = await self.api.send_respecting_rate_limit(
            method="POST",
            url=f"{self.api.url}/public/invoices/{invoice_id}/payment-option",
            json={"asset_symbol": "USDC"},
        )
        self.checks.require(
            pick_reply.status_code == 200, message=f"pick USDC: {pick_reply.status_code} {pick_reply.text[:200]}"
        )
        picked = pick_reply.json()
        self.checks.require(
            picked["status"] == "awaiting_payment"
            and picked["chain"]["id"] == self.network.chain_key
            and picked["chain"]["evm_chain_id"] == self.network.chain_id
            and picked["asset"]["symbol"] == "USDC"
            and picked["deposit_address"] is not None
            and picked["payment_options"] == [],
            message=f"after the pick: {picked['status']} {picked['chain']} {picked['payment_options']}",
        )
        return invoice_id

    async def check_payment_link_invoices_are_paged(self) -> dict[str, object]:
        """The link says what it asks, offers and has left, and holds no invoices; its list route gives them newest first,
        one per page, the last page without a cursor. The links' own list pages the same way."""
        payment_link_ids = []
        for note in ("e2e shapes, first link", "e2e shapes, second link"):
            link_reply = await self.api.send_respecting_rate_limit(
                method="POST",
                url=f"{self.api.url}/payment-links",
                headers=self.api.account_headers,
                json={
                    "price": {"amount": "1", "currency": "USD"},
                    "accepted_assets": {self.network.chain_key: ["USDC"]},
                    "quantity": 3,
                    "note": note,
                },
            )
            self.checks.require(
                link_reply.status_code == 201, message=f"link create: {link_reply.status_code} {link_reply.text[:200]}"
            )
            payment_link_ids.append(str(link_reply.json()["id"]))
        payment_link_id = payment_link_ids[-1]
        slot_invoice_ids = []
        for _ in range(3):
            slot_reply = await self.api.send_respecting_rate_limit(
                method="POST",
                url=f"{self.api.url}/public/payment-links/{payment_link_id}/invoices",
                json={"chain_id": self.network.chain_key, "asset_symbol": "USDC"},
            )
            self.checks.require(
                slot_reply.status_code == 201, message=f"slot: {slot_reply.status_code} {slot_reply.text[:200]}"
            )
            slot_invoice_ids.append(str(slot_reply.json()["id"]))
        link_reply = await self.http_client.get(
            f"{self.api.url}/payment-links/{payment_link_id}", headers=self.api.account_headers
        )
        self.checks.require(
            link_reply.status_code == 200, message=f"link read: {link_reply.status_code} {link_reply.text[:200]}"
        )
        payment_link = link_reply.json()
        offered_pairs = [
            (option["chain"]["id"], option["asset"]["symbol"]) for option in payment_link["payment_options"]
        ]
        self.checks.require(
            payment_link["slots_left"] == 0
            and payment_link["price"] == {"amount": "1.00", "currency": "USD"}
            and offered_pairs == [(self.network.chain_key, "USDC")],
            message=f"link read: {payment_link}",
        )
        self.checks.require("invoices" not in payment_link, message="the link's own answer holds its invoices")
        listed_invoices = await self.api.read_list_pages(
            f"/payment-links/{payment_link_id}/invoices", headers=self.api.account_headers, limit=1, page_count=4
        )
        self.checks.require(
            [invoice["id"] for invoice in listed_invoices] == slot_invoice_ids[::-1],
            message=f"the link's invoices {[invoice['id'] for invoice in listed_invoices]}, made {slot_invoice_ids}",
        )
        self.checks.require(
            all(invoice["payment_link_id"] == payment_link_id for invoice in listed_invoices),
            message="an invoice of another link",
        )
        newest_links = await self.api.read_list_pages(
            "/payment-links", headers=self.api.account_headers, limit=1, page_count=2
        )
        self.checks.require(
            [payment_link["id"] for payment_link in newest_links] == payment_link_ids[::-1],
            message=f"the newest links {[payment_link['id'] for payment_link in newest_links]}, made {payment_link_ids}",
        )
        for closed_link_id in payment_link_ids:
            close_reply = await self.api.send_respecting_rate_limit(
                method="POST",
                url=f"{self.api.url}/payment-links/{closed_link_id}/close",
                headers=self.api.account_headers,
            )
            self.checks.require(
                close_reply.status_code == 200,
                message=f"link close: {close_reply.status_code} {close_reply.text[:200]}",
            )
        return {"payment_link_id": payment_link_id, "link_invoice_ids": slot_invoice_ids}

    async def check_unknown_request_fields_are_rejected(self, *, invoice_id: str) -> list[str]:
        """Each body would be taken without its one field the API does not know: 400 naming that field, nothing made or
        changed by a request that says something the API would not have done."""
        price: dict[str, object] = {"amount": "1", "currency": "USD"}
        creation_fields: dict[str, object] = {"price": price, "accepted_assets": {self.network.chain_key: ["USDC"]}}
        invalid_requests: list[tuple[str, str, dict[str, object], str]] = [
            ("POST", "/invoices", {**creation_fields, "amount": "1"}, "amount"),
            ("POST", "/invoices", {**creation_fields, "currency": "USD"}, "currency"),
            ("POST", "/invoices", {**creation_fields, "chain": self.network.chain_key}, "chain"),
            ("POST", "/invoices", {**creation_fields, "assets": ["USDC"]}, "assets"),
            ("POST", "/invoices", {**creation_fields, "accuracy_percent": "1"}, "accuracy_percent"),
            ("POST", "/invoices", {**creation_fields, "refresh_expired": True}, "refresh_expired"),
            ("POST", "/invoices", {**creation_fields, "price": {**price, "amount_usd": "1"}}, "price.amount_usd"),
            ("POST", "/public/invoices", {**creation_fields, "amount_usd": "1"}, "amount_usd"),
            (
                "POST",
                "/payment-links",
                {**creation_fields, "quantity": 1, "chains": [self.network.chain_key]},
                "chains",
            ),
            ("POST", "/schedules", {**creation_fields, "interval": "daily", "assets_by_chain": {}}, "assets_by_chain"),
            (
                "POST",
                "/deposit-addresses",
                {"customer_reference": "e2e-shapes", "chain": self.network.chain_key},
                "chain",
            ),
            (
                "POST",
                f"/public/invoices/{invoice_id}/payment-option",
                {"asset_symbol": "USDC", "asset": "USDC"},
                "asset",
            ),
            (
                "POST",
                f"/invoices/{invoice_id}/refunds",
                {"to_address": DEV_ADDRESSES[0], "amount": "1", "sender": DEV_ADDRESSES[0]},
                "sender",
            ),
            (
                "PATCH",
                "/account",
                {"accuracy_percent_by_chain": {self.network.chain_key: "1"}},
                "accuracy_percent_by_chain",
            ),
            (
                "PATCH",
                "/account",
                {"chain_settings": {self.network.chain_key: {"accuracy_percent": "1"}}},
                f"chain_settings.{self.network.chain_key}.accuracy_percent",
            ),
        ]
        checked_fields = []
        for method, path, request_body, unknown_field in invalid_requests:
            reply = await self.api.send_respecting_rate_limit(
                method=method, url=f"{self.api.url}{path}", json=request_body, headers=self.api.account_headers
            )
            error_document = reply.json()
            self.checks.require(
                reply.status_code == 400
                and error_document["detail"] == "validation_error"
                and error_document["field"] == unknown_field,
                message=f"{method} {path} with {unknown_field}: {reply.status_code} {reply.text[:200]}",
            )
            checked_fields.append(f"{path} {unknown_field}")
        return checked_fields
