"""
auth.py - احراز هویت JWT و کنترل دسترسی مبتنی بر نقش (RBAC) برای سامانه LCC
"""

import re
from typing import Optional, Iterable, Set
from fastapi import Request, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.core.security import decode_access_token
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.user import User

VALID_ROLES: Set[str] = {"ADMIN", "SUPERVISOR", "OPERATOR", "VIEWER"}

# مسیرهای عمومی بدون نیاز به لاگین (صفحه ورود، فایل‌های استاتیک و تله‌متری لبه جتسون)
PUBLIC_EXACT_PATHS = {
    "/",
    "/login",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/health",
    "/favicon.ico",
}
PUBLIC_PREFIXES = (
    "/static/",
    "/storage/",
)
TELEMETRY_PATH_RE = re.compile(r"^/api/v1/fleet/devices/[^/]+/telemetry$")

PAGE_PATHS = {
    "/dashboard",
    "/persons",
    "/persons/enroll",
    "/clusters",
    "/reports",
    "/topology",
    "/fleet",
    "/users",
}


def extract_token_from_request(request: Request) -> Optional[str]:
    """استخراج توکن JWT از هدر Authorization یا کوکی access_token یا پارامتر کوئری"""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        tok = auth_header[7:].strip()
        if tok:
            return tok

    cookie_tok = request.cookies.get("access_token")
    if cookie_tok:
        return cookie_tok.strip()

    return None


async def resolve_active_user(token: Optional[str], db: Optional[AsyncSession] = None) -> Optional[User]:
    """اعتبارسنجی توکن JWT و بازیابی کاربر فعال از دیتابیس"""
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload:
        return None

    user_id = payload.get("id")
    username = payload.get("sub")
    if not user_id and not username:
        return None

    async def _fetch(session: AsyncSession) -> Optional[User]:
        if user_id is not None:
            res = await session.execute(select(User).where(User.id == int(user_id)))
        else:
            res = await session.execute(select(User).where(User.username == str(username)))
        return res.scalar_one_or_none()

    if db is not None:
        user = await _fetch(db)
    else:
        async with AsyncSessionLocal() as session:
            user = await _fetch(session)

    if not user or not user.is_active:
        return None
    return user


def check_api_rbac(method: str, path: str, role: str) -> Optional[str]:
    """
    بررسی سطح دسترسی (RBAC) بر اساس متد HTTP و مسیر API.
    در صورت عدم مجوز، متن خطای فارسی برمی‌گرداند؛ در غیر این صورت None.
    """
    m = method.upper()
    p = (path or "/").rstrip("/") or "/"
    r = (role or "VIEWER").upper()

    # مدیریت کاربران و سطوح دسترسی فقط برای ADMIN
    if p == "/api/v1/users" or p.startswith("/api/v1/users/"):
        if r != "ADMIN":
            return "مدیریت کاربران و سطوح دسترسی فقط برای مدیر کل سامانه (ADMIN) مجاز است."
        return None

    # تنظیم قوانین امنیتی، زون‌ها، تنظیم دوربین‌ها، همگام‌سازی گالری و ریستارت لبه: ADMIN و SUPERVISOR
    if (
        (p.startswith("/api/v1/rules") and m in ("POST", "PUT", "PATCH", "DELETE"))
        or (p.startswith("/api/v1/cameras") and m in ("POST", "PUT", "PATCH", "DELETE"))
        or (p == "/api/v1/persons/sync-gallery" and m == "POST")
        or (p.endswith("/restart") and p.startswith("/api/v1/fleet/"))
    ):
        if r not in ("ADMIN", "SUPERVISOR"):
            return "تغییر قوانین، تنظیمات دوربین، همگام‌سازی گالری و فرمان سخت‌افزاری فقط برای ADMIN یا SUPERVISOR مجاز است."
        return None

    # حذف پرسنل یا حذف خوشه: ADMIN و SUPERVISOR
    if (
        (p.startswith("/api/v1/persons/") and m == "DELETE")
        or (p.startswith("/api/v1/clusters/") and m == "DELETE")
        or (p == "/api/v1/clusters/batch-delete" and m == "POST")
    ):
        if r not in ("ADMIN", "SUPERVISOR"):
            return "حذف پرونده پرسنل یا تاریخچه خوشه‌ها فقط برای ADMIN یا SUPERVISOR مجاز است."
        return None

    # خواندن داده‌ها و جستجوی فارنزیک برای همه نقش‌های فعال مجاز است
    if m == "GET" or p == "/api/v1/persons/search-by-face":
        return None

    # سایر عملیات تغییردهنده (ثبت/ویرایش پرسنل، تایید آلارم، ادغام/ارتقای خوشه): ADMIN, SUPERVISOR, OPERATOR
    if r not in ("ADMIN", "SUPERVISOR", "OPERATOR"):
        return "حساب کاربری با نقش فقط‌خواندنی (VIEWER) مجاز به ایجاد تغییر یا تایید آلارم نیست."

    return None


def require_roles(allowed_roles: Iterable[str]):
    """وابستگی کمکی FastAPI برای کنترل صریح نقش کاربر روی روت‌های حساس"""
    allowed = {x.upper() for x in allowed_roles}

    async def _dependency(request: Request) -> User:
        user: Optional[User] = getattr(request.state, "user", None)
        if not user:
            token = extract_token_from_request(request)
            user = await resolve_active_user(token)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="نشست کاربری نامعتبر یا منقضی شده است."
            )
        if user.role.upper() not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="نقش کاربری شما مجوز دسترسی به این بخش را ندارد."
            )
        return user

    return _dependency
