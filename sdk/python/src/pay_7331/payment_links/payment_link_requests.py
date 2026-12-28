from pay_7331.invoices.price_body_builder import PriceBodyBuilder
from pay_7331.models import AcceptedAssets, Amount, PriceInput
from pay_7331.payment_links.models import CreatePaymentLinkBody
from pay_7331.transport.amount_formatter import AmountFormatter
from pay_7331.transport.models import ApiRequest, PageQuery


class PaymentLinkRequests:
    """The requests ``PaymentLinks`` and ``AsyncPaymentLinks`` send."""

    def create(
        self,
        *,
        price: PriceInput,
        quantity: int,
        accepted_assets: AcceptedAssets | None,
        destination_address: str | None,
        allow_contract_destination: bool,
        note: str | None,
        lifetime_seconds: int | None,
        underpayment_tolerance_percent: Amount | None,
        return_url: str | None,
    ) -> ApiRequest:
        return ApiRequest(
            method="POST",
            path=("payment-links",),
            body=CreatePaymentLinkBody(
                price=PriceBodyBuilder().build_price_body(price),
                quantity=quantity,
                accepted_assets=accepted_assets,
                destination_address=destination_address,
                allow_contract_destination=allow_contract_destination,
                note=note,
                lifetime_seconds=lifetime_seconds,
                underpayment_tolerance_percent=AmountFormatter().format_amount(underpayment_tolerance_percent)
                if underpayment_tolerance_percent is not None
                else None,
                return_url=return_url,
            ),
        )

    def get(self, payment_link_id: str) -> ApiRequest:
        return ApiRequest(method="GET", path=("payment-links", payment_link_id))

    def list(self, *, limit: int | None, cursor: str | None) -> ApiRequest:
        return ApiRequest(method="GET", path=("payment-links",), query=PageQuery(limit=limit, cursor=cursor))

    def list_invoices(self, payment_link_id: str, *, limit: int | None, cursor: str | None) -> ApiRequest:
        return ApiRequest(
            method="GET",
            path=("payment-links", payment_link_id, "invoices"),
            query=PageQuery(limit=limit, cursor=cursor),
        )

    def close(self, payment_link_id: str) -> ApiRequest:
        return ApiRequest(method="POST", path=("payment-links", payment_link_id, "close"))
