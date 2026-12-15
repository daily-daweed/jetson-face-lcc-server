"""
user_routes.py - اندپوینت‌های مدیریت کاربران سامانه، نقش‌ها (RBAC) و تغییر رمز عبور
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.core.auth import VALID_ROLES, require_roles
from lcc_server.app.core.database import get_db
from lcc_server.app.core.security import get_password_hash
from lcc_server.app.models.user import User

router = APIRouter(prefix="/api/v1/users", tags=["Users & RBAC"])


class UserCreateRequest(BaseModel):
    username: str
    full_name: str
    password: str
    role: str = "OPERATOR"
    is_active: bool = True


class UserUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None
    is_active: Optional[bool] = None


def _serialize_user(u: User) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "full_name": u.full_name,
        "role": u.role,
        "is_active": u.is_active,
        "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


@router.get("")
async def list_users(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_roles(["ADMIN"]))
):
    """فهرست کلیه کاربران و سطح دسترسی‌های ثبت‌شده (فقط ADMIN)"""
    res = await db.execute(select(User).order_by(User.id))
    return [_serialize_user(u) for u in res.scalars().all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreateRequest,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_roles(["ADMIN"]))
):
    """ایجاد کاربر جدید با رمز عبور هش‌شده bcrypt و نقش اختصاصی"""
    uname = (payload.username or "").strip().lower()
    fname = (payload.full_name or "").strip()
    pwd = payload.password or ""
    role = (payload.role or "OPERATOR").strip().upper()

    if len(uname) < 3 or " " in uname:
        raise HTTPException(status_code=400, detail="نام کاربری باید حداقل ۳ کاراکتر و بدون فاصله باشد.")
    if not fname:
        raise HTTPException(status_code=400, detail="نام و نام خانوادگی الزامی است.")
    if len(pwd) < 4:
        raise HTTPException(status_code=400, detail="رمز عبور باید حداقل ۴ کاراکتر باشد.")
    if role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"نقش کاربری '{role}' معتبر نیست.")

    existing = await db.execute(select(User).where(User.username == uname))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"نام کاربری '{uname}' قبلاً ثبت شده است.")

    user = User(
        username=uname,
        full_name=fname,
        password_hash=get_password_hash(pwd),
        role=role,
        is_active=bool(payload.is_active),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return {"status": "success", "message": f"کاربر '{uname}' ایجاد شد.", "user": _serialize_user(user)}


@router.put("/{user_id}")
async def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_roles(["ADMIN"]))
):
    """ویرایش مشخصات، نقش (RBAC)، وضعیت فعال یا بازنشانی رمز عبور کاربر"""
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر مورد نظر یافت نشد.")

    new_role = (payload.role.strip().upper() if payload.role is not None else user.role)
    if new_role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"نقش '{new_role}' معتبر نیست.")

    new_active = bool(payload.is_active) if payload.is_active is not None else user.is_active

    # جلوگیری از قفل شدن سامانه با غیرفعال‌کردن یا تنزل آخرین ADMIN فعال
    if user.id == admin.id and not new_active:
        raise HTTPException(status_code=400, detail="نمی‌توانید حساب کاربری فعال خودتان را غیرفعال کنید.")
    if user.role == "ADMIN" and (new_role != "ADMIN" or not new_active):
        active_admins = await db.scalar(
            select(func.count(User.id)).where(User.role == "ADMIN", User.is_active == True)
        ) or 0
        if active_admins <= 1:
            raise HTTPException(status_code=400, detail="حداقل یک مدیر کل (ADMIN) فعال باید در سامانه باقی بماند.")

    if payload.full_name is not None:
        fname = payload.full_name.strip()
        if not fname:
            raise HTTPException(status_code=400, detail="نام و نام خانوادگی نمی‌تواند خالی باشد.")
        user.full_name = fname

    if payload.password is not None and payload.password.strip():
        if len(payload.password.strip()) < 4:
            raise HTTPException(status_code=400, detail="رمز عبور جدید باید حداقل ۴ کاراکتر باشد.")
        user.password_hash = get_password_hash(payload.password.strip())

    user.role = new_role
    user.is_active = new_active

    await db.commit()
    await db.refresh(user)
    return {"status": "success", "message": f"اطلاعات کاربر '{user.username}' به‌روزرسانی شد.", "user": _serialize_user(user)}


@router.delete("/{user_id}")
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_roles(["ADMIN"]))
):
    """حذف کاربر از سامانه"""
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر یافت نشد.")

    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="نمی‌توانید حساب خودتان را حذف کنید.")

    if user.role == "ADMIN" and user.is_active:
        active_admins = await db.scalar(
            select(func.count(User.id)).where(User.role == "ADMIN", User.is_active == True)
        ) or 0
        if active_admins <= 1:
            raise HTTPException(status_code=400, detail="حذف آخرین مدیر کل (ADMIN) مجاز نیست.")

    uname = user.username
    await db.delete(user)
    await db.commit()
    return {"status": "success", "message": f"کاربر '{uname}' حذف شد."}
