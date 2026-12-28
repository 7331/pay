"""Failures of a settlement pass callers tell apart."""


class E2eInjectedResolveFailureError(RuntimeError):
    """Raised only by the fork e2e's ``PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE`` hook (configuration.py)."""


class PassReadUnavailableError(RuntimeError):
    """A read this operation's step needs failed in the pass's reads; the step fails alone and runs next pass."""


class ReplacementRefusedError(RuntimeError):
    """A replacement attempt cannot be signed now (its call no longer estimates, or the key cannot pay its gas); the
    newest stored attempt is rebroadcast instead. ``reason`` is the log event's."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
