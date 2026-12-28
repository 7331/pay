from app.payments.settlements.models import OperatorKeyReport


class OperatorKeyReportFormatter:
    """Writes the operator key report as the lines ``operator list-keys``, ``treasury status`` and ``reconcile`` print."""

    def format_lines(self, report: OperatorKeyReport) -> list[str]:
        lines = [report.summary]
        for row in report.rows:
            nonce_text = f"nonce {row.latest_nonce} (allocator next {row.allocator_next_nonce})"
            lines.append(
                f"  key {row.key_id if row.key_id is not None else '-'}\t{row.role}\t{row.status}\t{row.operator_address}"
                f"\t{nonce_text}\t{row.active_operations} active operations"
                + ("" if row.configured else "\tno longer configured")
            )
            if row.reason:
                lines.append(f"    why: {row.reason}")
            if row.balances:
                lines.append("    holds: " + ", ".join(f"{amount} {symbol}" for symbol, amount in row.balances.items()))
            if row.allowances:
                lines.append(
                    "    allowance: " + ", ".join(f"{symbol} {text}" for symbol, text in row.allowances.items())
                )
        if report.treasury_balances:
            lines.append(
                "  treasury Safe holds: "
                + ", ".join(f"{amount} {symbol}" for symbol, amount in report.treasury_balances.items())
            )
        lines.extend(f"  - {finding.message}" for finding in report.findings)
        return lines
