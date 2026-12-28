from app.payments.settlements.models import OperatorKeyReport, OperatorKeyRow


class OperatorKeyReportFormatter:
    """Writes the operator key report as the lines ``operator list-keys``, ``treasury status`` and ``reconcile`` print."""

    def format_lines(self, report: OperatorKeyReport) -> list[str]:
        lines = [report.summary]
        for row in report.rows:
            lines.extend(self.format_key_lines(row))
        if report.treasury_balances:
            lines.append(f"  treasury Safe holds: {self.format_amounts(report.treasury_balances)}")
        lines.extend(f"  - {finding.message}" for finding in report.findings)
        return lines

    def format_key_lines(self, row: OperatorKeyRow) -> list[str]:
        nonce_text = f"nonce {row.latest_nonce} (allocator next {row.allocator_next_nonce})"
        lines = [
            f"  key {row.key_id if row.key_id is not None else '-'}\t{row.role}\t{row.status}\t{row.operator_address}"
            f"\t{nonce_text}\t{row.active_operations} active operations"
            + ("" if row.configured else "\tno longer configured")
        ]
        if row.reason:
            lines.append(f"    why: {row.reason}")
        if row.balances:
            lines.append(f"    holds: {self.format_amounts(row.balances)}")
        if row.allowances:
            lines.append("    allowance: " + ", ".join(f"{symbol} {text}" for symbol, text in row.allowances.items()))
        return lines

    def format_amounts(self, amount_by_symbol: dict[str, str]) -> str:
        return ", ".join(f"{amount} {symbol}" for symbol, amount in amount_by_symbol.items())
