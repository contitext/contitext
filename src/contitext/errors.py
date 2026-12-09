"""Errors every surface (MCP, REST, terminal) reports the same way."""


class ContitextError(Exception):
    status = 400
    code = "invalid_request"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message, **self.details}


class Unauthorized(ContitextError):
    status, code = 401, "unauthorized"


class Forbidden(ContitextError):
    status, code = 403, "forbidden"


class NotFound(ContitextError):
    status, code = 404, "not_found"


class Conflict(ContitextError):
    status, code = 409, "conflict"


class Invalid(ContitextError):
    status, code = 422, "invalid"
