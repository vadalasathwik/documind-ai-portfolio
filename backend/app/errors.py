"""Safe errors mapped to stable API codes."""

from typing import Any


class ProviderUnavailable(Exception):
    pass


class ModelUnavailable(Exception):
    pass


class ProviderTimeout(Exception):
    pass


class InvalidProviderResponse(Exception):
    def __init__(self, *, provider_metrics: dict[str, Any] | None = None, response_duration_ms: int | None = None) -> None:
        super().__init__()
        self.provider_metrics = provider_metrics or {}
        self.response_duration_ms = response_duration_ms


class InferenceBusy(Exception):
    pass


class ContextTooLarge(Exception):
    pass


class ExecutionBudgetExceeded(Exception):
    pass


class UserQuotaExceeded(Exception):
    pass
