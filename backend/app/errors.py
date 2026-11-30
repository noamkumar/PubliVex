from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: dict[str, Any] | None = None,
        *,
        warnings: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or {}
        self.warnings = warnings

    def to_payload(self) -> dict[str, Any]:
        error_body: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "fields": self.fields,
        }
        if self.warnings is not None:
            error_body["warnings"] = self.warnings
        return {"error": error_body}
