"""
report_routes.py - اندپوینت‌های تحلیل تاریخچه رویدادها، استعلام و خروجی اکسل (.xlsx)
"""

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.core.database import get_db
from lcc_server.app.services.report_service import report_service

router = APIRouter(prefix="/api/v1/reports", tags=["Reports & Analytics"])


def _parse_date_bounds(
    start_time: Optional[datetime],
    end_time: Optional[datetime],
    date_from: Optional[str],
    date_to: Optional[str],
):
    if date_from and not start_time:
        try:
            start_time = datetime.strptime(date_from, "%Y-%m-%d")
        except ValueError:
            pass
    if date_to and not end_time:
        try:
            end_time = datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
        except ValueError:
            pass
    return start_time, end_time


@router.get("/summary")
async def get_reports_summary(
    start_time: Optional[datetime] = Query(None),
    end_time: Optional[datetime] = Query(None),
    date_from: Optional[str] = Query(None, description="تاریخ شروع به فرمت YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="تاریخ پایان به فرمت YYYY-MM-DD"),
    camera_code: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    watchlist_code: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """خلاصه آماری کل بازه فیلترشده شامل تفکیک دوربین و نمودار ساعتی اوج تردد"""
    start_time, end_time = _parse_date_bounds(start_time, end_time, date_from, date_to)
    return await report_service.get_events_summary(
        session=db,
        start_time=start_time,
        end_time=end_time,
        camera_code=camera_code,
        status_filter=status_filter,
        watchlist_code=watchlist_code,
        department=department,
        search=search,
    )


@router.get("/events")
async def get_events_report(
    start_time: Optional[datetime] = Query(None),
    end_time: Optional[datetime] = Query(None),
    date_from: Optional[str] = Query(None, description="تاریخ شروع به فرمت YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="تاریخ پایان به فرمت YYYY-MM-DD"),
    camera_code: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    watchlist_code: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=200),
    db: AsyncSession = Depends(get_db)
):
    """استعلام صفحه‌بندی‌شده رویدادها با اعمال فیلترهای زمانی، مکانی، بیومتریک و پرسنلی"""
    start_time, end_time = _parse_date_bounds(start_time, end_time, date_from, date_to)

    return await report_service.get_events_paginated(
        session=db,
        start_time=start_time,
        end_time=end_time,
        camera_code=camera_code,
        status_filter=status_filter,
        watchlist_code=watchlist_code,
        department=department,
        search=search,
        page=page,
        page_size=page_size
    )


@router.get("/export-excel")
async def export_excel_report(
    start_time: Optional[datetime] = Query(None),
    end_time: Optional[datetime] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    camera_code: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    watchlist_code: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db)
):
    """دانلود خروجی رسمی شیت اکسل (.xlsx) از داده‌های تردد و هشدارهای امنیتی"""
    start_time, end_time = _parse_date_bounds(start_time, end_time, date_from, date_to)

    excel_buffer = await report_service.generate_excel_report(
        session=db,
        start_time=start_time,
        end_time=end_time,
        camera_code=camera_code,
        status_filter=status_filter,
        watchlist_code=watchlist_code,
        department=department,
        search=search
    )

    filename = f"surveillance_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        excel_buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )

