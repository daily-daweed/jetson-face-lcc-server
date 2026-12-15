"""
report_service.py - سرویس جامع تحلیل، آمارگیری و تولید خروجی رسمی اکسل (.xlsx) با openpyxl
"""

import io
import logging
from datetime import datetime
from typing import Optional, List, Dict, Any

import openpyxl
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage
from sqlalchemy import select, desc, func, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lcc_server.app.core.config import settings
from lcc_server.app.services.storage_service import storage_service
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.event import Event
from lcc_server.app.models.person import Person
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.anonymous import AnonymousCluster

logger = logging.getLogger("lcc.report_service")


class ReportService:
    @staticmethod
    def _build_event_filters(
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        camera_code: Optional[str] = None,
        status_filter: Optional[str] = None,
        watchlist_code: Optional[str] = None,
        department: Optional[str] = None,
        search: Optional[str] = None,
    ):
        """ساخت شرط‌های مشترک فیلتر رویدادها بین جدول، خلاصه آماری و خروجی اکسل."""
        filters = []
        needs_watchlist_join = False
        if start_time:
            filters.append(Event.timestamp >= start_time)
        if end_time:
            filters.append(Event.timestamp <= end_time)
        if camera_code:
            filters.append(Event.camera_code == camera_code)
        if status_filter:
            filters.append(Event.recognition_status == status_filter.upper())
        if search:
            s = f"%{search.strip()}%"
            filters.append(
                (Event.person_name.ilike(s))
                | (Person.full_name.ilike(s))
                | (Person.person_code.ilike(s))
                | (Event.camera_code.ilike(s))
            )
        if watchlist_code:
            needs_watchlist_join = True
            filters.append(Watchlist.code == watchlist_code.upper())
        if department:
            filters.append(Person.department.ilike(f"%{department.strip()}%"))
        return filters, needs_watchlist_join

    @classmethod
    async def get_events_summary(
        cls,
        session: AsyncSession,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        camera_code: Optional[str] = None,
        status_filter: Optional[str] = None,
        watchlist_code: Optional[str] = None,
        department: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """محاسبه آمار تجمیعی، تفکیک دوربین و توزیع ۲۴ ساعته اوج تردد روی کل بازه فیلترشده."""
        filters, needs_wl = cls._build_event_filters(
            start_time=start_time,
            end_time=end_time,
            camera_code=camera_code,
            status_filter=status_filter,
            watchlist_code=watchlist_code,
            department=department,
            search=search,
        )

        def apply_joins_and_filters(q):
            q = q.outerjoin(Person, Event.person_id == Person.id)
            if needs_wl:
                q = q.outerjoin(Watchlist, Person.watchlist_id == Watchlist.id)
            if filters:
                q = q.where(and_(*filters))
            return q

        # ۱. تفکیک وضعیت تشخیص روی کل بازه
        status_stmt = apply_joins_and_filters(
            select(Event.recognition_status, func.count(Event.id))
        ).group_by(Event.recognition_status)
        status_rows = (await session.execute(status_stmt)).all()

        known_count = 0
        unknown_count = 0
        blacklist_count = 0
        other_count = 0
        total_items = 0
        for st, cnt in status_rows:
            c_int = int(cnt or 0)
            total_items += c_int
            s_up = str(st or "").upper()
            if s_up == "KNOWN":
                known_count += c_int
            elif s_up == "UNKNOWN":
                unknown_count += c_int
            elif s_up == "BLACKLIST":
                blacklist_count += c_int
            else:
                other_count += c_int

        # ۲. تعداد رویدادهای دارای هشدار در بازه فیلترشده
        alarm_stmt = apply_joins_and_filters(
            select(func.count(func.distinct(Event.id))).join(Alarm, Alarm.event_id == Event.id)
        )
        alarm_events_count = int((await session.execute(alarm_stmt)).scalar() or 0)

        # ۳. توزیع ترافیک به تفکیک دوربین
        cam_rows = (
            await session.execute(
                apply_joins_and_filters(select(Event.camera_code, func.count(Event.id)))
                .group_by(Event.camera_code)
            )
        ).all()
        cam_name_map = {
            r[0]: r[1]
            for r in (await session.execute(select(Camera.camera_code, Camera.name))).all()
        }
        by_camera = [
            {
                "camera_code": c_code or "unknown",
                "camera_name": cam_name_map.get(c_code) or c_code or "دوربین",
                "count": int(cnt or 0),
            }
            for c_code, cnt in cam_rows
        ]
        by_camera.sort(key=lambda x: x["count"], reverse=True)

        # ۴. توزیع ساعتی ۲۴ ساعته برای نمودار اوج تردد
        hour_expr = func.strftime("%H", Event.timestamp)
        hour_rows = (
            await session.execute(
                apply_joins_and_filters(select(hour_expr, func.count(Event.id)))
                .group_by(hour_expr)
            )
        ).all()
        hour_map = {int(h): int(cnt or 0) for h, cnt in hour_rows if h is not None and str(h).isdigit()}
        hourly_counts = [
            {"hour": h, "label": f"{h:02d}:00", "count": hour_map.get(h, 0)}
            for h in range(24)
        ]
        peak_item = max(hourly_counts, key=lambda x: x["count"], default={"hour": 0, "label": "00:00", "count": 0})

        return {
            "total_items": total_items,
            "known_count": known_count,
            "unknown_count": unknown_count,
            "blacklist_count": blacklist_count,
            "other_count": other_count + blacklist_count,
            "alarm_events_count": alarm_events_count,
            "by_camera": by_camera,
            "hourly_counts": hourly_counts,
            "peak_hour": peak_item["label"] if peak_item["count"] > 0 else "-",
            "peak_hour_count": peak_item["count"],
        }

    @staticmethod
    async def get_events_paginated(
        session: AsyncSession,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        camera_code: Optional[str] = None,
        status_filter: Optional[str] = None,
        watchlist_code: Optional[str] = None,
        department: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 30
    ) -> Dict[str, Any]:
        """استعلام رویدادهای تردد با اعمال فیلترهای ترکیبی و صفحه‌بندی"""
        stmt = (
            select(Event)
            .outerjoin(Person, Event.person_id == Person.id)
            .options(
                selectinload(Event.camera),
                selectinload(Event.person).selectinload(Person.watchlist),
                selectinload(Event.anonymous_cluster),
                selectinload(Event.alarms)
            )
            .order_by(desc(Event.timestamp))
        )
        count_stmt = select(func.count(Event.id)).outerjoin(Person, Event.person_id == Person.id)

        filters, needs_wl = ReportService._build_event_filters(
            start_time=start_time,
            end_time=end_time,
            camera_code=camera_code,
            status_filter=status_filter,
            watchlist_code=watchlist_code,
            department=department,
            search=search,
        )
        if needs_wl:
            stmt = stmt.outerjoin(Watchlist, Person.watchlist_id == Watchlist.id)
            count_stmt = count_stmt.outerjoin(Watchlist, Person.watchlist_id == Watchlist.id)

        if filters:
            cond = and_(*filters)
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        # محاسبه تعداد کل
        total_res = await session.execute(count_stmt)
        total_items = total_res.scalar() or 0

        # اعمال صفحه‌بندی
        offset = (page - 1) * page_size
        stmt = stmt.limit(page_size).offset(offset)
        res = await session.execute(stmt)
        events = res.scalars().all()

        items = []
        for ev in events:
            wl_code = "UNKNOWN"
            wl_name = "ناشناس"
            wl_color = "#f59e0b"
            p_code = None
            dept = None

            if ev.person:
                p_code = ev.person.person_code
                dept = ev.person.department
                if ev.person.watchlist:
                    wl_code = ev.person.watchlist.code
                    wl_name = ev.person.watchlist.name
                    wl_color = ev.person.watchlist.color_hex
            elif ev.anonymous_cluster:
                p_code = ev.anonymous_cluster.cluster_id
                dept = "خوشه موقت"

            alarms_text = ", ".join([a.message for a in ev.alarms]) if ev.alarms else None
            live_name = (ev.person.full_name if ev.person else None) or ev.person_name or "ناشناس"
            snap_url = f"/storage/{ev.snapshot_path}" if ev.snapshot_path else None
            raw_url = storage_service.resolve_event_raw_url(ev.snapshot_path, ev.raw_metadata)
            bbox_list = storage_service.parse_bbox_list(ev.bbox, ev.raw_metadata)
            frame_w, frame_h = storage_service.extract_frame_size(ev.raw_metadata)
            crop_url = storage_service.resolve_event_crop_url(
                event_id=ev.id,
                snapshot_path=ev.snapshot_path,
                raw_metadata=ev.raw_metadata,
                bbox_list=bbox_list,
                cluster_avatar_path=(ev.anonymous_cluster.representative_avatar_path if ev.anonymous_cluster else None),
            )

            items.append({
                "id": ev.id,
                "timestamp": ev.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                "camera_code": ev.camera_code,
                "camera_name": ev.camera.name if ev.camera else ev.camera_code,
                "person_id": ev.person_id,
                "person_code": p_code or "-",
                "person_name": live_name,
                "person_avatar": f"/storage/{ev.person.avatar_path}" if (ev.person and ev.person.avatar_path) else None,
                "crop_url": crop_url,
                "bbox": bbox_list,
                "frame_width": frame_w or None,
                "frame_height": frame_h or None,
                "department": dept or "عمومی",
                "watchlist_code": wl_code,
                "watchlist_name": wl_name,
                "watchlist_color": wl_color,
                "recognition_status": ev.recognition_status,
                "confidence": int(round(ev.confidence * 100)),
                "dwell_seconds": int(round(ev.dwell_seconds)),
                "snapshot_url": raw_url or snap_url,
                "raw_snapshot_url": raw_url or snap_url,
                "full_snapshot_url": snap_url,
                "alarms_count": len(ev.alarms),
                "alarms_text": alarms_text
            })

        total_pages = (total_items + page_size - 1) // page_size if total_items > 0 else 1

        return {
            "total_items": total_items,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "items": items
        }

    @classmethod
    async def generate_excel_report(
        cls,
        session: AsyncSession,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        camera_code: Optional[str] = None,
        status_filter: Optional[str] = None,
        watchlist_code: Optional[str] = None,
        department: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 5000
    ) -> io.BytesIO:
        """
        تولید شیت رسمی اکسل (.xlsx) با استایل صنعتی، چیدمان راست به چپ (RTL)،
        رنگ‌بندی وضعیت‌ها و متادیتای کامل تردد.
        """
        # واکشی رکوردها
        data = await cls.get_events_paginated(
            session=session,
            start_time=start_time,
            end_time=end_time,
            camera_code=camera_code,
            status_filter=status_filter,
            watchlist_code=watchlist_code,
            department=department,
            search=search,
            page=1,
            page_size=limit
        )
        events = data["items"]

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "گزارش تردد پرسنل و مانیتورینگ"

        # فعال‌سازی چیدمان راست‌به‌چپ (RTL) مخصوص زبان فارسی
        ws.sheet_view.rightToLeft = True

        # رنگ‌ها و قلم‌ها
        font_title = Font(name="Vazirmatn", size=15, bold=True, color="FFFFFF")
        font_meta = Font(name="Vazirmatn", size=9, italic=True, color="475569")
        font_header = Font(name="Vazirmatn", size=10, bold=True, color="FFFFFF")
        font_cell = Font(name="Vazirmatn", size=9)
        font_cell_bold = Font(name="Vazirmatn", size=9, bold=True)

        fill_title = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
        fill_header = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        fill_row_even = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
        fill_row_odd = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

        # کادربندی سلول‌ها
        thin_border_side = Side(style="thin", color="CBD5E1")
        cell_border = Border(
            left=thin_border_side,
            right=thin_border_side,
            top=thin_border_side,
            bottom=thin_border_side
        )

        align_center = Alignment(horizontal="center", vertical="center")
        align_right = Alignment(horizontal="right", vertical="center")

        # ۱. ردیف عنوان اداری
        ws.merge_cells("A1:L1")
        title_cell = ws["A1"]
        title_cell.value = "گزارش جامع پایش تصویری و رویدادهای تردد — مرکز مانیتورینگ LCC"
        title_cell.font = font_title
        title_cell.fill = fill_title
        title_cell.alignment = align_center
        ws.row_dimensions[1].height = 36

        # ۲. ردیف اطلاعات فراداده گزارش
        ws.merge_cells("A2:L2")
        meta_cell = ws["A2"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        filter_summary = f"فیلترها: {camera_code or 'همه دوربین‌ها'} | وضعیت: {status_filter or 'کلیه وضعیت‌ها'}"
        meta_cell.value = f"زمان صدور گزارش: {now_str}  |  تعداد کل رکوردها: {len(events)}  |  {filter_summary}"
        meta_cell.font = font_meta
        meta_cell.alignment = align_center
        ws.row_dimensions[2].height = 20

        # ۳. هدر ستون‌ها
        headers = [
            ("A", "ردیف", 8),
            ("B", "کد پرسنلی / شناسه", 18),
            ("C", "نام و نام خانوادگی", 22),
            ("D", "دپارتمان / بخش", 18),
            ("E", "لیست مراقبت", 15),
            ("F", "دوربین / موقعیت", 18),
            ("G", "تاریخ و زمان تردد", 20),
            ("H", "وضعیت بیومتریک", 15),
            ("I", "درصد اطمینان", 12),
            ("J", "مدت حضور (ثانیه)", 15),
            ("K", "هشدارهای امنیتی و آلارم", 30),
            ("L", "تصویر تردد (فول‌فریم با کادر هوش مصنوعی)", 25),
        ]

        ws.row_dimensions[3].height = 28
        for col_letter, header_title, col_width in headers:
            cell = ws[f"{col_letter}3"]
            cell.value = header_title
            cell.font = font_header
            cell.fill = fill_header
            cell.alignment = align_center
            cell.border = cell_border
            ws.column_dimensions[col_letter].width = col_width

        # ۴. درج ردیف‌های داده
        row_idx = 4
        for idx, ev in enumerate(events, start=1):
            fill = fill_row_even if idx % 2 == 0 else fill_row_odd
            ws.row_dimensions[row_idx].height = 54 if idx <= 600 else 24

            ws[f"A{row_idx}"] = idx
            ws[f"B{row_idx}"] = ev["person_code"]
            ws[f"C{row_idx}"] = ev["person_name"]
            ws[f"D{row_idx}"] = ev["department"]
            ws[f"E{row_idx}"] = ev["watchlist_name"]
            ws[f"F{row_idx}"] = f"{ev['camera_name']} ({ev['camera_code']})"
            ws[f"G{row_idx}"] = ev["timestamp"]
            ws[f"H{row_idx}"] = ev["recognition_status"]
            ws[f"I{row_idx}"] = f"{ev['confidence']}%"
            ws[f"J{row_idx}"] = ev["dwell_seconds"]
            ws[f"K{row_idx}"] = ev["alarms_text"] or "عادی (بدون هشدار)"

            # درج تصویر فول‌فریم تردد با کادر مشخص‌شده هوش مصنوعی در ستون L
            snap_url = ev.get("snapshot_url")
            l_cell = ws[f"L{row_idx}"]
            image_inserted = False

            if snap_url:
                rel_snap = snap_url.replace("/storage/", "").lstrip("/")
                snap_disk_path = settings.STORAGE_DIR / rel_snap
                if snap_disk_path.is_file() and idx <= 600:
                    try:
                        with PILImage.open(snap_disk_path) as pimg:
                            thumb = pimg.copy()
                            thumb.thumbnail((120, 68), PILImage.Resampling.LANCZOS)
                            thumb_bio = io.BytesIO()
                            thumb.save(thumb_bio, format="JPEG", quality=85)
                            thumb_bio.seek(0)
                            xl_img = XLImage(thumb_bio)
                            xl_img.width = thumb.width
                            xl_img.height = thumb.height
                            ws.add_image(xl_img, f"L{row_idx}")
                            image_inserted = True
                    except Exception:
                        pass

            if not image_inserted:
                l_cell.value = "مشاهده فریم" if snap_url else "فاقد تصویر"
                if snap_url:
                    l_cell.font = Font(name="Vazirmatn", size=9, color="0284C7", underline="single")

            # اعمال استایل به سلول‌ها
            for col_letter, _, _ in headers:
                c = ws[f"{col_letter}{row_idx}"]
                if not (col_letter == "L" and not image_inserted and snap_url):
                    c.font = font_cell
                c.fill = fill
                c.border = cell_border
                c.alignment = align_center if col_letter in ["A", "B", "E", "G", "H", "I", "J", "L"] else align_right

            # هایلایت رنگی برای موارد بحرانی و لیست سیاه
            if ev["watchlist_code"] == "BLACKLIST" or ev["alarms_count"] > 0:
                ws[f"C{row_idx}"].font = Font(name="Vazirmatn", size=9, bold=True, color="DC2626")
                ws[f"K{row_idx}"].font = Font(name="Vazirmatn", size=9, bold=True, color="DC2626")

            row_idx += 1

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return output


report_service = ReportService()

