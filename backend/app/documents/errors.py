"""Stable, user-safe document processing errors."""


class DocumentError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class DocumentCancelled(Exception):
    """Raised when a bounded local job observes a cancellation request."""
