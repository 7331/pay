# accounts.id is a bigint identity, so an id outside 1 .. 2**63 - 1 names no account.
MAXIMUM_ACCOUNT_ID = 2**63 - 1


class OperatorAccountIDsParser:
    """Reads ``PAY_OPERATOR_ACCOUNT_IDS`` (``InvoiceSettings.operator_account_ids_text``): account ids, comma-separated."""

    def split_account_id_texts(self, operator_account_ids_text: str) -> list[str]:
        return [
            account_id_text.strip()
            for account_id_text in operator_account_ids_text.split(",")
            if account_id_text.strip()
        ]

    def raise_if_operator_account_ids_are_invalid(self, operator_account_ids_text: str) -> None:
        account_id_texts = self.split_account_id_texts(operator_account_ids_text)
        if not all(
            account_id_text.isascii()
            and account_id_text.isdecimal()
            and 1 <= int(account_id_text) <= MAXIMUM_ACCOUNT_ID
            for account_id_text in account_id_texts
        ):
            raise ValueError("PAY_OPERATOR_ACCOUNT_IDS must be comma-separated account ids from 1 to 2**63 - 1")
        if len({int(account_id_text) for account_id_text in account_id_texts}) != len(account_id_texts):
            raise ValueError("PAY_OPERATOR_ACCOUNT_IDS lists an account id twice")

    def parse_operator_account_ids(self, operator_account_ids_text: str) -> tuple[int, ...]:
        """The account ids in the setting's order."""
        return tuple(int(account_id_text) for account_id_text in self.split_account_id_texts(operator_account_ids_text))

    def find_operator_alert_account_id(self, operator_account_ids_text: str) -> int | None:
        """The account operator alerts go to: the first of ``PAY_OPERATOR_ACCOUNT_IDS``."""
        operator_account_ids = self.parse_operator_account_ids(operator_account_ids_text)
        return operator_account_ids[0] if operator_account_ids else None
