"""Account endpoints: sign-up, sign-in, sign-out, profile, password, reset; and the administration of accounts.

Every change here must carry the web app's header (accounts.CLIENT_HEADER): a page on another site cannot send it, so it
cannot sign someone in or out, or change their account, through their browser.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from resolver import accounts, auth, config
from resolver.api.deps import User

router = APIRouter(tags=["accounts"])


def from_app(request: Request) -> None:
    if not request.headers.get(accounts.CLIENT_HEADER):
        raise HTTPException(403, "this request must come from the Resolver app")


App = Depends(from_app)


class RegisterIn(BaseModel):
    name: str = Field(max_length=200)
    email: str = Field(max_length=300)
    password: str = Field(max_length=500)
    title: str = Field(default="", max_length=200)
    department: str = Field(default="", max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=300)
    password: str = Field(max_length=500)


class ProfileIn(BaseModel):
    name: str = Field(max_length=200)
    title: str = Field(default="", max_length=200)
    department: str = Field(default="", max_length=200)


class PasswordIn(BaseModel):
    current: str = Field(max_length=500)
    new: str = Field(max_length=500)


class ForgotIn(BaseModel):
    email: str = Field(max_length=300)


class ResetIn(BaseModel):
    token: str = Field(max_length=200)
    new: str = Field(max_length=500)


class AccountUpdateIn(BaseModel):
    role: str | None = Field(default=None, max_length=40)
    department: str | None = Field(default=None, max_length=200)
    disabled: bool | None = None


def _set_cookie(request: Request, response: Response, token: str) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"
    response.set_cookie(accounts.COOKIE, token, max_age=int(config.settings.session_days * 86400), httponly=True,
                        secure=secure, samesite="lax", path="/")


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


@router.get("/api/auth/config")
def auth_config():
    """What the sign-in screen offers on this installation."""
    s = config.settings
    return {"registration": s.allow_registration, "demo_personas": s.demo_personas, "public_mode": s.public_mode,
            "password_min": accounts.PASSWORD_MIN, "password_reset": accounts.reset_available(),
            "password_reset_note": None if accounts.reset_available() else accounts.RESET_UNAVAILABLE}


@router.post("/api/auth/register", dependencies=[App])
def register(body: RegisterIn, request: Request, response: Response):
    user = accounts.register(body.name, body.email, body.password, body.title, body.department)
    _set_cookie(request, response, accounts.start_session(user["id"]))
    return auth.public_user(user)


@router.post("/api/auth/login", dependencies=[App])
def login(body: LoginIn, request: Request, response: Response):
    user = accounts.authenticate(body.email, body.password, _address(request))
    _set_cookie(request, response, accounts.start_session(user["id"]))
    return auth.public_user(user)


@router.post("/api/auth/logout", dependencies=[App])
def logout(request: Request, response: Response):
    accounts.end_session(request.cookies.get(accounts.COOKIE))
    response.delete_cookie(accounts.COOKIE, path="/")
    return {"ok": True}


@router.post("/api/auth/profile", dependencies=[App])
def update_profile(body: ProfileIn, user=User):
    return auth.public_user(accounts.update_profile(user, body.name, body.title, body.department))


@router.post("/api/auth/password", dependencies=[App])
def change_password(body: PasswordIn, request: Request, user=User):
    accounts.change_password(user, body.current, body.new, request.cookies.get(accounts.COOKIE))
    return {"ok": True}


@router.post("/api/auth/forgot", dependencies=[App])
def forgot(body: ForgotIn, request: Request):
    accounts.request_reset(body.email, str(request.base_url))
    return {"ok": True, "detail": "If an account uses this email, a reset link has been issued."}


@router.post("/api/auth/reset", dependencies=[App])
def reset(body: ResetIn):
    accounts.reset_password(body.token, body.new)
    return {"ok": True}


# Under /api/admin: refused as a whole in public mode (limits.py), where anyone may pick the admin persona.

@router.get("/api/admin/accounts")
def list_accounts(user=User):
    return accounts.list_accounts(user)


@router.post("/api/admin/accounts/{user_id}", dependencies=[App])
def update_account(user_id: str, body: AccountUpdateIn, user=User):
    return auth.public_user(accounts.update_account(user, user_id, body.role, body.department, body.disabled))
