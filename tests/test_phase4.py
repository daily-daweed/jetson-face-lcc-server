"""
test_phase4.py - تست جامع فاز چهارم: خوشه‌بندی ناشناس‌ها، موتور قوانین/آلارم‌ها و خروجی اکسل
"""

import asyncio
import io
import json
from datetime import datetime, timezone, time
import numpy as np
import openpyxl
import httpx
from sqlalchemy import select, delete

from lcc_server.app.main import app
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.event import Event
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.person import Person
from lcc_server.app.models.rule import Rule
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.services.rule_engine import rule_engine
from lcc_server.app.services.clustering_service import clustering_service
from lcc_server.app.services.report_service import report_service


async def test_rule_engine_and_alarms():
    print("\n🚨 ۱. تست موتور ارزیابی قوانین و صدور هشدارهای نظارتی (Rule Engine)...")
    
    async with AsyncSessionLocal() as session:
        # ۱. تست قانون ورود لیست سیاه
        p_res = await session.execute(select(Person).where(Person.person_code == "P_9999"))
        blacklist_person = p_res.scalar_one_or_none()
        if not blacklist_person:
            from lcc_server.app.models.watchlist import Watchlist
            wl_res = await session.execute(select(Watchlist).where(Watchlist.code == "BLACKLIST"))
            bl_wl = wl_res.scalar_one_or_none()
            blacklist_person = Person(
                person_code="P_9999",
                full_name="سارق فراری (تست لیست سیاه)",
                watchlist_id=bl_wl.id if bl_wl else None,
                is_active=True
            )
            session.add(blacklist_person)
            await session.commit()
        assert blacklist_person is not None, "Blacklist test person P_9999 not found"

        ev_bl = Event(
            timestamp=datetime.now(timezone.utc),
            camera_id=1,
            camera_code="cam_0",
            recognition_status="KNOWN",
            person_id=blacklist_person.id,
            person_name=blacklist_person.full_name,
            confidence=0.96,
            quality_score=0.90,
            spoof_score=0.05,
            track_id=101,
            dwell_seconds=5.0
        )
        session.add(ev_bl)
        await session.flush()

        alarms_bl = await rule_engine.evaluate_event(session, ev_bl)
        assert len(alarms_bl) >= 1, "Blacklist alarm was not triggered"
        assert alarms_bl[0].severity == "CRITICAL"
        print(f"  ✔️ Blacklist Rule Passed: Triggered {alarms_bl[0].severity} alarm: '{alarms_bl[0].message}'")

        # ۲. تست قانون تردد خارج از ساعات اداری (AFTER_HOURS)
        night_time = datetime(2026, 11, 14, 23, 30, 0, tzinfo=timezone.utc)
        ev_night = Event(
            timestamp=night_time,
            camera_id=2,
            camera_code="cam_1",
            recognition_status="KNOWN",
            person_id=1,
            person_name="کارمند عادی",
            confidence=0.92,
            quality_score=0.88,
            spoof_score=0.02,
            track_id=102,
            dwell_seconds=8.0
        )
        session.add(ev_night)
        await session.flush()

        alarms_night = await rule_engine.evaluate_event(session, ev_night)
        assert any(a.severity == "WARNING" and "خارج از ساعات" in a.message for a in alarms_night)
        print("  ✔️ After-Hours Rule Passed: Triggered WARNING alarm for 23:30 transit")

        # ۳. تست قانون پرسه زدن و توقف طولانی (LOITERING)
        ev_loiter = Event(
            timestamp=datetime.now(timezone.utc),
            camera_id=3,
            camera_code="cam_2",
            recognition_status="UNKNOWN",
            person_id=None,
            person_name="ناشناس",
            confidence=0.0,
            quality_score=0.85,
            spoof_score=0.05,
            track_id=103,
            dwell_seconds=45.0  # بیش از ۳۰ ثانیه
        )
        session.add(ev_loiter)
        await session.flush()

        alarms_loiter = await rule_engine.evaluate_event(session, ev_loiter)
        assert any("پرسه زدن" in a.message for a in alarms_loiter)
        print("  ✔️ Loitering Rule Passed: Triggered alarm for 45s dwell time")

        # پاک‌سازی رویدادهای موقت تست
        await session.rollback()


async def test_anonymous_clustering_and_promotion():
    print("\n👤 ۲. تست خوشه‌بندی برداری افراد ناشناس و ارتقا به هویت رسمی...")

    # تولید دو بردار ۵۱۲ بعدی هم‌جهت با شباهت بالا (نزدیک به ۰.۹۷)
    np.random.seed(42)
    base_v = np.random.randn(512).astype(np.float32)
    base_v = base_v / np.linalg.norm(base_v)

    similar_v = base_v + np.random.randn(512).astype(np.float32) * 0.01
    similar_v = similar_v / np.linalg.norm(similar_v)

    distinct_v = np.random.randn(512).astype(np.float32)
    distinct_v = distinct_v / np.linalg.norm(distinct_v)

    async with AsyncSessionLocal() as session:
        # ۱. اولین تردد ناشناس -> ایجاد خوشه جدید
        c1 = await clustering_service.find_or_create_cluster(
            session=session,
            emb_bytes=base_v.tobytes(),
            snap_rel_path="snaps/test_snap_1.jpg",
            cam_code="cam_0",
            capture_time=datetime.now(),
            quality_score=0.85
        )
        assert c1 is not None
        c1_id = c1.id
        c1_tag = c1.cluster_id
        print(f"  ✔️ First Unknown Ingested -> Created Cluster '{c1_tag}' (Sightings: {c1.sighting_count})")

        # ۲. دومین تردد چهره مشابه -> الحاق به همان خوشه قبلی
        c2 = await clustering_service.find_or_create_cluster(
            session=session,
            emb_bytes=similar_v.tobytes(),
            snap_rel_path="snaps/test_snap_2.jpg",
            cam_code="cam_1",
            capture_time=datetime.now(),
            quality_score=0.92
        )
        assert c2.id == c1_id, "Similar face was not grouped into the same cluster"
        assert c2.sighting_count == 2
        print(f"  ✔️ Similar Unknown Ingested -> Merged into '{c2.cluster_id}' (Sightings: {c2.sighting_count})")

        # ۳. تست ارتقای خوشه به فرد رسمی (Promote Cluster to Person)
        promote_res = await clustering_service.promote_cluster_to_person(
            session=session,
            cluster_id=c1_id,
            full_name="مهندس هویت جدید (تست)",
            department="فناوری و هوش مصنوعی",
            job_title="کارشناس بینایی ماشین",
            watchlist_code="STAFF"
        )
        assert promote_res["status"] == "success"
        promoted_p = promote_res["person"]
        assert promoted_p["person_code"].startswith("PRS-")
        print(f"  ✔️ Promoted Cluster -> Person Created: '{promoted_p['full_name']}' with Code {promoted_p['person_code']}")

        # پاک‌سازی
        await session.execute(delete(Person).where(Person.person_code == promoted_p["person_code"]))
        await session.execute(delete(AnonymousCluster).where(AnonymousCluster.id == c1_id))
        await session.commit()


async def test_reporting_and_excel_export():
    print("\n📊 ۳. تست سیستم گزارش‌گیری و تولید خروجی اکسل (.xlsx)...")

    async with AsyncSessionLocal() as session:
        # تولید خروجی اکسل در حافظه
        excel_stream = await report_service.generate_excel_report(session=session, limit=100)
        assert isinstance(excel_stream, io.BytesIO)
        content_len = len(excel_stream.getvalue())
        assert content_len > 1000, "Excel output is suspiciously small"

        # بارگذاری فایل تولیدشده با openpyxl جهت اعتبارسنجی ساختار
        wb = openpyxl.load_workbook(excel_stream)
        ws = wb.active
        assert ws.sheet_view.rightToLeft is True, "Sheet is not set to Right-To-Left (RTL)"
        assert "گزارش جامع پایش تصویری" in str(ws["A1"].value)
        assert ws["B3"].value == "کد پرسنلی / شناسه"
        assert ws["C3"].value == "نام و نام خانوادگی"
        print(f"  ✔️ Excel File Generated Validated ({content_len} bytes, RTL Verified, OpenPyXL Checked)")


async def test_api_endpoints_and_web_views():
    print("\n🌐 ۴. تست اندپوینت‌های API فاز ۴ و رندر صفحات وب...")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # ۱. تست رندر صفحه گزارش‌ها
        resp_reports = await client.get("/reports")
        assert resp_reports.status_code == 200
        assert "سامانه گزارش‌گیری رسمی و تاریخچه رویدادهای تردد" in resp_reports.text
        print("  ✔️ GET /reports -> 200 OK (Reports & Excel Portal Rendered)")

        # ۲. تست رندر صفحه خوشه‌ها
        resp_clusters = await client.get("/clusters")
        assert resp_clusters.status_code == 200
        assert "بانک خوشه‌بندی هوشمند چهره‌های ناشناس" in resp_clusters.text
        print("  ✔️ GET /clusters -> 200 OK (Anonymous Clusters Portal Rendered)")

        # ۳. تست اندپوینت لیست خوشه‌ها
        resp_c_api = await client.get("/api/v1/clusters")
        assert resp_c_api.status_code == 200
        print(f"  ✔️ GET /api/v1/clusters -> 200 OK (Found {len(resp_c_api.json())} cluster(s))")

        # ۴. تست اندپوینت دانلود اکسل
        resp_excel = await client.get("/api/v1/reports/export-excel")
        assert resp_excel.status_code == 200
        assert "spreadsheetml" in resp_excel.headers.get("content-type", "")
        print(f"  ✔️ GET /api/v1/reports/export-excel -> 200 OK ({len(resp_excel.content)} bytes)")

        # ۵. تست اندپوینت قوانین
        resp_rules = await client.get("/api/v1/rules")
        assert resp_rules.status_code == 200
        assert len(resp_rules.json()) >= 5
        print(f"  ✔️ GET /api/v1/rules -> 200 OK ({len(resp_rules.json())} active rules retrieved)")


async def main():
    print("=" * 70)
    print("🚀 STARTING LCC PHASE 4 VERIFICATION SUITE")
    print("=" * 70)

    await test_rule_engine_and_alarms()
    await test_anonymous_clustering_and_promotion()
    await test_reporting_and_excel_export()
    await test_api_endpoints_and_web_views()

    print("\n" + "=" * 70)
    print("🎉 ALL PHASE 4 TESTS PASSED WITH 100% SUCCESS!")
    print("=" * 70)


if __name__ == "__main__":
    asyncio.run(main())
