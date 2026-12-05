"""领域异常：对外统一成可机器识别的 4xx，不把 SQL 细节漏给调用方。"""

from __future__ import annotations


class DomainError(Exception):
    """带业务码的 4xx。code 是稳定字符串，前端和测试都按它断言。"""

    status_code = 400

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field

    def payload(self) -> dict:
        body = {"code": self.code, "message": self.message}
        if self.field:
            body["field"] = self.field
        return body


class NotFound(DomainError):
    status_code = 404


class Unprocessable(DomainError):
    status_code = 422


class Conflict(DomainError):
    status_code = 409
