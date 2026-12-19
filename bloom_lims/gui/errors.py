from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse


class AuthenticationRequiredException(HTTPException):
    def __init__(self, detail: str = "Authentication required"):
        super().__init__(status_code=401, detail=detail)


class MissingCognitoEnvVarsException(HTTPException):
    def __init__(
        self, message: str = "The Cognito environment variables are not found."
    ):
        super().__init__(status_code=401, detail=message)


class RequireAuthException(HTTPException):
    def __init__(self, detail: str):
        super().__init__(status_code=403, detail=detail)


async def authentication_required_exception_handler(
    request: Request, _exc: AuthenticationRequiredException
):
    next_path = request.url.path
    if hasattr(request.app.state, "bloom_attempts"):
        from bloom_lims.gui.staff_session import PRIVATE

        if (
            request.method != "GET"
            or next_path.startswith("/api/")
            or request.headers.get("authorization")
            or "application/json" in request.headers.get("accept", "")
        ):
            return JSONResponse(
                {"detail": "Authentication required"}, status_code=401, headers=PRIVATE
            )
        return RedirectResponse(
            f"/login?next={quote(next_path, safe='/')}",
            status_code=303,
            headers=PRIVATE,
        )
    if request.url.query:
        next_path += f"?{request.url.query}"
    reason = getattr(request.state, "cognito_auth_reason", None)
    redirect_url = f"/login?next={quote(next_path, safe='/')}"
    if reason:
        redirect_url += f"&reason={quote(str(reason))}"
    return RedirectResponse(url=redirect_url)


async def require_auth_exception_handler(_request: Request, _exc: RequireAuthException):
    return RedirectResponse(url="/login")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(
        AuthenticationRequiredException, authentication_required_exception_handler
    )
    app.add_exception_handler(RequireAuthException, require_auth_exception_handler)
