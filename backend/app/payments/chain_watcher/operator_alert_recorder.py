"""Turns problems into alerts on the operator's account: once when a problem starts, then as often as their Discord
setting asks. A problem not seen for a while is over, so it alerts again when it comes back. A
database lock keeps the API and the watcher from alerting twice."""

from datetime import timedelta
import time

import structlog

from app.infrastructure.postgres.client import SessionFactory
from app.payments.account_events.service import AccountEventService
from app.payments.account_webhooks.service import AccountWebhookService
from app.payments.chain_watcher.enums import OperatorAlertOutcome
from app.payments.chains.service import ChainsService
from app.payments.invoices.configuration import InvoiceConfigurationReader, InvoiceSettings
from app.payments.settlements.models import ReconciliationFinding

logger = structlog.get_logger(__name__)

# The watcher's and the API's checks run once a minute and write a lasting problem every 5 minutes; a deploy or a slow
# tick may skip a few.
OPERATOR_ALERT_PROBLEM_CLEARED_AFTER = timedelta(minutes=20)
# The host's backup timer fires hourly (RandomizedDelaySec=5m), and a hung run (TimeoutStartSec=1h) holds the next.
HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER = timedelta(hours=3)
# The ip-api key's rejection is seen only while a screened lookup left its 10-minute marker: quiet nights are gaps.
IP_API_KEY_ALERT_PROBLEM_CLEARED_AFTER = timedelta(days=1)
# Rows no source has seen this long are deleted: the longest window above.
OPERATOR_ALERT_PROBLEM_FORGOTTEN_AFTER = IP_API_KEY_ALERT_PROBLEM_CLEARED_AFTER
# A process writes a lasting problem's ``last_seen_at`` this often at most, not on every check.
OPERATOR_ALERT_PROBLEM_SEEN_REFRESH_AFTER = timedelta(minutes=5)
# A reminder is due this much early: sightings come up to a refresh, or a timer's random delay, apart, and a strict
# cut-off would push it a whole cycle.
OPERATOR_ALERT_REMINDER_SLACK = timedelta(minutes=10)


class OperatorAlertRecorder:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        invoice_settings: InvoiceSettings,
        public_base_url: str,
        chains_service: ChainsService,
    ) -> None:
        self.session_factory = session_factory
        self.invoice_settings = invoice_settings
        self.operator_alert_account_id = InvoiceConfigurationReader().find_operator_alert_account_id(invoice_settings)
        self.public_base_url = public_base_url
        self.chains_service = chains_service
        # Problems this process recorded lately, so a problem that lasts does not query Postgres every check.
        self.last_recorded_monotonic_by_problem_key: dict[str, float] = {}

    async def record_new_findings(
        self,
        findings: list[ReconciliationFinding],
        *,
        chain_key: str | None,
        problem_cleared_after: timedelta = OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
    ) -> OperatorAlertOutcome:
        """Records each finding with an ``alert_kind`` as seen, and alerts the ones that opened or whose reminder is
        due."""
        now_monotonic = time.monotonic()
        refresh_after_seconds = OPERATOR_ALERT_PROBLEM_SEEN_REFRESH_AFTER.total_seconds()
        self.last_recorded_monotonic_by_problem_key = {
            problem_key: recorded_monotonic
            for problem_key, recorded_monotonic in self.last_recorded_monotonic_by_problem_key.items()
            if now_monotonic - recorded_monotonic < refresh_after_seconds
        }
        due_findings = [
            finding
            for finding in findings
            if finding.alert_kind is not None and finding.problem_key not in self.last_recorded_monotonic_by_problem_key
        ]
        if not due_findings:
            return OperatorAlertOutcome.NOTHING_DUE
        outcome = await self.record_due_findings(
            due_findings, chain_key=chain_key, problem_cleared_after=problem_cleared_after
        )
        # Only once committed: a failed transaction recorded nothing, so the next check tries these again.
        self.last_recorded_monotonic_by_problem_key.update(
            dict.fromkeys((finding.problem_key for finding in due_findings), now_monotonic)
        )
        return outcome

    async def record_due_findings(
        self, due_findings: list[ReconciliationFinding], *, chain_key: str | None, problem_cleared_after: timedelta
    ) -> OperatorAlertOutcome:
        async with self.session_factory() as session, session.begin():
            account_event_service = AccountEventService(
                session, public_base_url=self.public_base_url, chains_service=self.chains_service
            )
            account_webhook_service = AccountWebhookService(
                session,
                public_base_url=self.public_base_url,
                chains_service=self.chains_service,
                invoice_settings=self.invoice_settings,
                allow_private_hosts=False,
            )
            account_found, recorded_findings = await account_event_service.record_operator_alert_findings(
                due_findings,
                operator_alert_account_id=self.operator_alert_account_id,
                find_repeat_hours=account_webhook_service.find_operator_alert_repeat_hours,
                chain_key=chain_key,
                problem_cleared_after=problem_cleared_after,
                forgotten_after=OPERATOR_ALERT_PROBLEM_FORGOTTEN_AFTER,
                reminder_slack=OPERATOR_ALERT_REMINDER_SLACK,
            )
        if not account_found:
            for finding in due_findings:
                self.log_operator_alert(finding, chain_key=chain_key, recorded_on_account=False)
            return OperatorAlertOutcome.LOGGED_ONLY
        for finding in recorded_findings:
            self.log_operator_alert(finding, chain_key=chain_key, recorded_on_account=True)
        return OperatorAlertOutcome.RECORDED if recorded_findings else OperatorAlertOutcome.NOTHING_DUE

    def log_operator_alert(
        self, finding: ReconciliationFinding, *, chain_key: str | None, recorded_on_account: bool
    ) -> None:
        logger.warning(
            "Operator alert: something needs the operator (kept on the operator account's /activity)",
            chain_key=chain_key,
            alert_kind=finding.alert_kind,
            problem_key=finding.problem_key,
            recorded_on_account=recorded_on_account,
        )
