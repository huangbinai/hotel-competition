"""Errors shared by PMS adapters and their inventory and booking operations."""


class PmsValidationError(ValueError):
    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(f"{code}: {message}")


def conflict(code: str, message: str) -> PmsValidationError:
    return PmsValidationError(code, message, http_status=409)
