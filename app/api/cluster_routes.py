"""
cluster_routes.py - اندپوینت‌های مدیریت خوشه‌های افراد ناشناس و ارتقا به هویت رسمی
"""

import re
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Form, status, Body
from pydantic import BaseModel
from sqlalchemy import select, desc, or_, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lcc_server.app.core.database import get_db
from lcc_server.app.core.config import settings
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.models.event import Event
from lcc_server.app.models.person import Person
from lcc_server.app.services.clustering_service import clustering_service

router = APIRouter(prefix="/api/v1/clusters", tags=["Anonymous Clusters"])


def clean_media_url(path: Optional[str]) -> Optional[str]:
    """تولید آدرس معتبر و نرمال وب برای فایل‌های ذخیره‌شده در پوشه storage"""
    if not path:
        return None
    p = str(path).strip().lstrip("/")
    if p.startswith("storage/"):
        p = p[len("storage/"):]
    return f"/storage/{p}"


def resolve_full_frame_url(path: Optional[str]) -> Optional[str]:
    """یافتن آدرس عکس فول‌فریم متناظر با کراپ چهره جهت نمایش در لایت‌باکس"""
    if not path:
        return None
    p = str(path).strip().lstrip("/")
    if p.startswith("storage/"):
        p = p[len("storage/"):]
    if "_crop_" in p:
        full_candidate = re.sub(r'_crop_\d+\.jpg$', '_full.jpg', p)
        if (settings.STORAGE_DIR / full_candidate).is_file():
            return f"/storage/{full_candidate}"
    return f"/storage/{p}"


@router.get("")
async def list_clusters(
    is_identified: Optional[bool] = Query(None),
    camera_code: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    sort_by: str = Query("last_seen", pattern="^(last_seen|sighting_count|first_seen)$"),
    min_sightings: int = Query(1, ge=1),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db)
):
    """فهرست خوشه‌های افراد ناشناس با فیلتر، مرتب‌سازی و شمارش تعداد دوربین‌های متمایز"""
    if sort_by == "sighting_count":
        stmt = select(AnonymousCluster).order_by(desc(AnonymousCluster.sighting_count), desc(AnonymousCluster.last_seen_time))
    elif sort_by == "first_seen":
        stmt = select(AnonymousCluster).order_by(desc(AnonymousCluster.first_seen_time))
    else:
        stmt = select(AnonymousCluster).order_by(desc(AnonymousCluster.last_seen_time))

    if is_identified is not None:
        stmt = stmt.where(AnonymousCluster.is_identified == is_identified)

    if min_sightings > 1:
        stmt = stmt.where(AnonymousCluster.sighting_count >= min_sightings)

    if camera_code and camera_code.strip():
        c_code = camera_code.strip()
        event_subquery = (
            select(Event.anonymous_cluster_id)
            .where(Event.camera_code == c_code)
            .where(Event.anonymous_cluster_id.isnot(None))
        )
        stmt = stmt.where(
            or_(
                AnonymousCluster.first_seen_cam == c_code,
                AnonymousCluster.last_seen_cam == c_code,
                AnonymousCluster.id.in_(event_subquery)
            )
        )

    if from_date and from_date.strip():
        try:
            fd_str = from_date.strip()
            fd = datetime.fromisoformat(fd_str)
            stmt = stmt.where(AnonymousCluster.last_seen_time >= fd)
        except Exception:
            pass

    if to_date and to_date.strip():
        try:
            td_str = to_date.strip()
            td = datetime.fromisoformat(td_str)
            if len(td_str) <= 10:
                td = td.replace(hour=23, minute=59, second=59)
            stmt = stmt.where(AnonymousCluster.first_seen_time <= td)
        except Exception:
            pass

    stmt = stmt.limit(limit)
    res = await db.execute(stmt)
    clusters = res.scalars().all()

    # واکشی اطلاعات پرسنل مرتبط و شمارش دوربین‌های متمایز برای هر خوشه
    identified_pids = [c.converted_person_id for c in clusters if c.is_identified and c.converted_person_id]
    person_map = {}
    if identified_pids:
        p_stmt = select(Person).options(selectinload(Person.watchlist)).where(Person.id.in_(identified_pids))
        p_res = await db.execute(p_stmt)
        person_map = {p.id: p for p in p_res.scalars().all()}

    cluster_ids = [c.id for c in clusters]
    cam_count_map = {}
    if cluster_ids:
        cam_cnt_stmt = (
            select(Event.anonymous_cluster_id, func.count(func.distinct(Event.camera_code)))
            .where(Event.anonymous_cluster_id.in_(cluster_ids))
            .group_by(Event.anonymous_cluster_id)
        )
        for cid, d_cnt in (await db.execute(cam_cnt_stmt)).all():
            cam_count_map[cid] = int(d_cnt or 0)

    output = []
    need_commit = False
    for c in clusters:
        actual_identified = c.is_identified
        watchlist_code = None
        person_name = None
        person_code = None

        if c.is_identified and c.converted_person_id:
            p = person_map.get(c.converted_person_id)
            if p is not None:
                person_name = p.full_name
                person_code = p.person_code
                watchlist_code = p.watchlist.code if p.watchlist else "STAFF"
            else:
                # فرد از لیست افراد حذف شده است؛ بازگرداندن خودکار خوشه به وضعیت ناشناس
                c.is_identified = False
                c.converted_person_id = None
                actual_identified = False
                need_commit = True
        elif c.is_identified and not c.converted_person_id:
            c.is_identified = False
            actual_identified = False
            need_commit = True

        output.append({
            "id": c.id,
            "cluster_id": c.cluster_id,
            "avatar_url": clean_media_url(c.representative_avatar_path),
            "full_snapshot_url": resolve_full_frame_url(c.representative_avatar_path),
            "first_seen_cam": c.first_seen_cam,
            "first_seen_time": c.first_seen_time.strftime("%Y-%m-%d %H:%M:%S") if c.first_seen_time else None,
            "last_seen_cam": c.last_seen_cam,
            "last_seen_time": c.last_seen_time.strftime("%Y-%m-%d %H:%M:%S") if c.last_seen_time else None,
            "sighting_count": c.sighting_count,
            "distinct_cameras_count": max(
                cam_count_map.get(c.id, 0),
                len({x for x in (c.first_seen_cam, c.last_seen_cam) if x}) or 1,
            ),
            "is_identified": actual_identified,
            "converted_person_id": c.converted_person_id,
            "watchlist_code": watchlist_code,
            "person_name": person_name,
            "person_code": person_code
        })

    if need_commit:
        await db.commit()

    return output


@router.get("/{cluster_id}")
async def get_cluster_detail(cluster_id: int, db: AsyncSession = Depends(get_db)):
    """دریافت جزئیات کامل خوشه و ترددهای ثبت‌شده در دوربین‌های مختلف"""
    stmt = select(AnonymousCluster).where(AnonymousCluster.id == cluster_id)
    res = await db.execute(stmt)
    cluster = res.scalar_one_or_none()
    if not cluster:
        raise HTTPException(status_code=404, detail="خوشه ناشناس مورد نظر یافت نشد.")

    # بررسی وضعیت تطبیق پرسنل در صورت ارتقای قبلی
    actual_identified = cluster.is_identified
    watchlist_code = None
    person_name = None
    person_code = None
    if cluster.is_identified and cluster.converted_person_id:
        p_stmt = select(Person).options(selectinload(Person.watchlist)).where(Person.id == cluster.converted_person_id)
        p_res = await db.execute(p_stmt)
        p = p_res.scalar_one_or_none()
        if p is not None:
            person_name = p.full_name
            person_code = p.person_code
            watchlist_code = p.watchlist.code if p.watchlist else "STAFF"
        else:
            cluster.is_identified = False
            cluster.converted_person_id = None
            actual_identified = False
            await db.commit()

    # دریافت رویدادهای اخیر این خوشه
    ev_stmt = (
        select(Event)
        .where(Event.anonymous_cluster_id == cluster.id)
        .order_by(desc(Event.timestamp))
        .limit(20)
    )
    ev_res = await db.execute(ev_stmt)
    events = ev_res.scalars().all()

    return {
        "id": cluster.id,
        "cluster_id": cluster.cluster_id,
        "avatar_url": clean_media_url(cluster.representative_avatar_path),
        "full_snapshot_url": resolve_full_frame_url(cluster.representative_avatar_path),
        "first_seen_cam": cluster.first_seen_cam,
        "first_seen_time": cluster.first_seen_time.strftime("%Y-%m-%d %H:%M:%S") if cluster.first_seen_time else None,
        "last_seen_cam": cluster.last_seen_cam,
        "last_seen_time": cluster.last_seen_time.strftime("%Y-%m-%d %H:%M:%S") if cluster.last_seen_time else None,
        "sighting_count": cluster.sighting_count,
        "is_identified": actual_identified,
        "converted_person_id": cluster.converted_person_id,
        "watchlist_code": watchlist_code,
        "person_name": person_name,
        "person_code": person_code,
        "recent_sightings": [
            {
                "id": ev.id,
                "timestamp": ev.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                "camera_code": ev.camera_code,
                "confidence": int(round(ev.confidence * 100)),
                "dwell_seconds": int(round(ev.dwell_seconds)),
                "snapshot_url": clean_media_url(ev.snapshot_path),
                "full_snapshot_url": resolve_full_frame_url(ev.snapshot_path),
                "snapshot_path": ev.snapshot_path
            }
            for ev in events
        ]
    }


@router.post("/{cluster_id}/promote")
async def promote_cluster(
    cluster_id: int,
    full_name: str = Form(...),
    department: Optional[str] = Form(None),
    job_title: Optional[str] = Form(None),
    watchlist_code: str = Form("STAFF"),
    notes: Optional[str] = Form(None),
    selected_photo_path: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db)
):
    """ارتقای خوشه ناشناس به فرد دارای هویت در دیتابیس با انتخاب عکس و تزریق میانگین پیراسته امبدینگ به جتسون"""
    try:
        return await clustering_service.promote_cluster_to_person(
            session=db,
            cluster_id=cluster_id,
            full_name=full_name,
            department=department,
            job_title=job_title,
            watchlist_code=watchlist_code,
            notes=notes,
            selected_photo_path=selected_photo_path
        )
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


class ClusterMergeRequest(BaseModel):
    person_id: int
    selected_photo_path: Optional[str] = None


@router.post("/{cluster_id}/merge")
async def merge_cluster(
    cluster_id: int,
    payload: ClusterMergeRequest,
    db: AsyncSession = Depends(get_db)
):
    """ادغام امبدینگ‌ها و عکس زاویه جدید یک خوشه ناشناس با پرونده پرسنلی از قبل ثبت‌شده"""
    try:
        return await clustering_service.merge_cluster_into_person(
            session=db,
            cluster_id=cluster_id,
            person_id=payload.person_id,
            selected_photo_path=payload.selected_photo_path
        )
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


class BatchDeleteRequest(BaseModel):
    cluster_ids: List[int]
    delete_events: bool = False  # برای حفظ کامل تاریخچه گزارشات، رویدادها هرگز حذف نمی‌شوند


@router.post("/batch-delete")
async def batch_delete_clusters(
    payload: BatchDeleteRequest,
    db: AsyncSession = Depends(get_db)
):
    """حذف دسته‌جمعی یا انتخابی خوشه‌های ناشناس با حفظ ۱۰۰٪ تاریخچه تردد در بخش گزارشات"""
    if not payload.cluster_ids:
        raise HTTPException(status_code=400, detail="هیچ خوشه‌ای برای حذف انتخاب نشده است.")

    c_stmt = select(AnonymousCluster).where(AnonymousCluster.id.in_(payload.cluster_ids))
    res = await db.execute(c_stmt)
    clusters_to_delete = res.scalars().all()

    if not clusters_to_delete:
        return {"deleted_count": 0, "message": "خوشه‌ای جهت حذف یافت نشد."}

    # ۱. حفظ قطعی تمام رویدادها و سوابق در بخش گزارشات
    # فقط پیوند این رویدادها با خوشه‌های حذف‌شده آزاد می‌شود تا در دیتابیس یتیم نشوند
    ev_stmt = select(Event).where(Event.anonymous_cluster_id.in_(payload.cluster_ids))
    ev_res = await db.execute(ev_stmt)
    events_to_unlink = ev_res.scalars().all()
    for ev in events_to_unlink:
        ev.anonymous_cluster_id = None

    # ۲. حذف رکوردهای خوشه‌های ناشناس
    for c in clusters_to_delete:
        await db.delete(c)

    await db.commit()

    return {
        "status": "success",
        "deleted_count": len(clusters_to_delete),
        "message": f"تعداد {len(clusters_to_delete)} خوشه ناشناس با موفقیت حذف شدند. تمامی سوابق تردد و گزارشات در بخش گزارشات سیستم به صورت کامل حفظ گردیدند."
    }


@router.delete("/{cluster_id}")
async def delete_single_cluster(
    cluster_id: int,
    db: AsyncSession = Depends(get_db)
):
    """حذف تکی یک خوشه ناشناس با حفظ کامل سوابق تردد در بخش گزارشات"""
    c_stmt = select(AnonymousCluster).where(AnonymousCluster.id == cluster_id)
    res = await db.execute(c_stmt)
    cluster = res.scalar_one_or_none()
    if not cluster:
        raise HTTPException(status_code=404, detail="خوشه ناشناس مورد نظر یافت نشد.")

    # حفظ کامل سوابق رویدادها در بخش گزارشات
    ev_stmt = select(Event).where(Event.anonymous_cluster_id == cluster.id)
    ev_res = await db.execute(ev_stmt)
    events = ev_res.scalars().all()
    for ev in events:
        ev.anonymous_cluster_id = None

    await db.delete(cluster)
    await db.commit()

    return {
        "status": "success",
        "message": f"خوشه ناشناس {cluster.cluster_id} با موفقیت حذف شد و تمام سوابق تردد آن در بخش گزارشات حفظ گردید."
    }

