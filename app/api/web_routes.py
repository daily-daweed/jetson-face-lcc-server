from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
from typing import Optional, List
from fastapi import APIRouter, Request, Depends, HTTPException, Body
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc, update

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import get_db
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.event import Event
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.edge_device import EdgeDevice

router = APIRouter()
templates = Jinja2Templates(directory=settings.APP_DIR / "templates")


@router.get("/", response_class=HTMLResponse)
async def index_redirect(request: Request):
    # Check if access_token cookie is present
    token = request.cookies.get("access_token")
    if not token:
        return RedirectResponse(url="/login")
    return RedirectResponse(url="/dashboard")


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    demo_mode = os.getenv("LCC_DEMO_MODE", "true").lower() in ("1", "true", "yes")
    return templates.TemplateResponse(request=request, name="login.html", context={"demo_mode": demo_mode})


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@router.get("/persons", response_class=HTMLResponse)
async def persons_page(request: Request):
    """صفحه مدیریت و راهنمای پرسنل ثبت‌شده و جستجوی بیومتریک"""
    return templates.TemplateResponse(request=request, name="persons.html", context={})


@router.get("/persons/enroll", response_class=HTMLResponse)
async def person_enroll_page(request: Request):
    """صفحه ثبت پرسنل جدید با پشتیبانی از پیش‌بارگذاری کراپ تردد"""
    snapshot = request.query_params.get("snapshot", "")
    name = request.query_params.get("name", "")
    return templates.TemplateResponse(
        request=request,
        name="person_enroll.html",
        context={"prefill_snapshot": snapshot, "prefill_name": name}
    )


@router.get("/clusters", response_class=HTMLResponse)
async def clusters_page(request: Request):
    """صفحه خوشه‌بندی افراد ناشناس و ردیابی ترددهای تکراری"""
    return templates.TemplateResponse(request=request, name="clusters.html", context={})


@router.get("/reports", response_class=HTMLResponse)
async def reports_page(request: Request):
    """صفحه گزارش‌های تحلیلی، لاگ ترددها و خروجی رسمی اکسل (.xlsx)"""
    return templates.TemplateResponse(request=request, name="reports.html", context={})


@router.get("/topology", response_class=HTMLResponse)
@router.get("/fleet", response_class=HTMLResponse)
async def topology_page(request: Request):
    """صفحه نقشه توپولوژی درختی سخت‌افزار، سلامت جتسون‌ها و دوربین‌ها"""
    return templates.TemplateResponse(request=request, name="topology.html", context={})


@router.get("/users", response_class=HTMLResponse)
async def users_page(request: Request):
    """صفحه مدیریت کاربران، نقش‌ها و سطوح دسترسی سامانه (RBAC)"""
    return templates.TemplateResponse(request=request, name="users.html", context={})


class AlarmAckRequest(BaseModel):
    status: str = "ACKNOWLEDGED"
    notes: Optional[str] = None


class BulkAlarmAckRequest(BaseModel):
    alarm_ids: Optional[List[int]] = None
    ack_all: bool = False
    severity: Optional[str] = None
    status: str = "ACKNOWLEDGED"
    notes: Optional[str] = None


@router.post("/api/v1/alarms/ack-bulk")
async def acknowledge_alarms_bulk(
    request: Request,
    payload: BulkAlarmAckRequest,
    db: AsyncSession = Depends(get_db)
):
    """تایید دسته‌جمعی هشدارهای انتخاب‌شده یا کلیه هشدارهای خوانده‌نشده"""
    target_status = (payload.status or "ACKNOWLEDGED").upper()
    if target_status not in ("ACKNOWLEDGED", "RESOLVED"):
        target_status = "ACKNOWLEDGED"

    values = {
        "status": target_status,
        "acknowledged_at": datetime.now(timezone.utc),
    }
    cur_user = getattr(request.state, "user", None)
    if cur_user is not None:
        values["acknowledged_by_user_id"] = cur_user.id
    if payload.notes is not None and payload.notes.strip():
        values["notes"] = payload.notes.strip()

    stmt = update(Alarm).values(**values)
    if payload.alarm_ids:
        stmt = stmt.where(Alarm.id.in_(payload.alarm_ids))
    elif payload.ack_all:
        stmt = stmt.where(Alarm.status == "UNREAD")
        if payload.severity and payload.severity.upper() != "ALL":
            stmt = stmt.where(Alarm.severity == payload.severity.upper())
    else:
        return {"status": "NO_OP", "updated_count": 0, "remaining_unread": 0}

    result = await db.execute(stmt)
    await db.commit()

    remaining_unread = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD")
    ) or 0

    return {
        "status": "SUCCESS",
        "updated_count": result.rowcount or 0,
        "remaining_unread": remaining_unread,
    }


@router.post("/api/v1/alarms/{alarm_id}/ack")
async def acknowledge_alarm(
    alarm_id: int,
    request: Request,
    payload: Optional[AlarmAckRequest] = Body(None),
    db: AsyncSession = Depends(get_db)
):
    """Acknowledge and dismiss an alarm with optional operator note."""
    target_status = (payload.status if payload and payload.status else "ACKNOWLEDGED").upper()
    if target_status not in ("ACKNOWLEDGED", "RESOLVED"):
        target_status = "ACKNOWLEDGED"

    values = {
        "status": target_status,
        "acknowledged_at": datetime.now(timezone.utc),
    }
    cur_user = getattr(request.state, "user", None)
    if cur_user is not None:
        values["acknowledged_by_user_id"] = cur_user.id
    if payload and payload.notes is not None and payload.notes.strip():
        values["notes"] = payload.notes.strip()

    stmt = update(Alarm).where(Alarm.id == alarm_id).values(**values)
    result = await db.execute(stmt)
    await db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Alarm not found")

    remaining_unread = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD")
    ) or 0
    return {
        "status": "SUCCESS",
        "message": "Alarm acknowledged",
        "remaining_unread": remaining_unread,
    }


@router.get("/api/v1/stats/today")
async def get_today_stats(db: AsyncSession = Depends(get_db)):
    """Get fast KPI metrics for today."""
    total_events = await db.scalar(select(func.count(Event.id)))
    known_events = await db.scalar(
        select(func.count(Event.id)).where(Event.recognition_status == "KNOWN")
    )
    unknown_events = await db.scalar(
        select(func.count(Event.id)).where(Event.recognition_status == "UNKNOWN")
    )
    active_alarms = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD")
    )
    online_cameras = await db.scalar(
        select(func.count(Camera.id)).where(Camera.status == "ONLINE")
    )

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=20)
    dev_res = await db.execute(select(EdgeDevice))
    connected_jetsons = 0
    for dev in dev_res.scalars().all():
        hb = dev.last_heartbeat
        if hb:
            if hb.tzinfo is None:
                hb = hb.replace(tzinfo=timezone.utc)
            if hb >= cutoff:
                connected_jetsons += 1

    return {
        "total_events": total_events or 0,
        "known_events": known_events or 0,
        "unknown_events": unknown_events or 0,
        "active_alarms": active_alarms or 0,
        "online_cameras": online_cameras or 0,
        "connected_jetsons": connected_jetsons,
        "system_status": "STABLE" if connected_jetsons > 0 else "EDGE_OFFLINE",
        "system_health": "نود لبه متصل" if connected_jetsons > 0 else "در انتظار اتصال نود لبه"
    }
