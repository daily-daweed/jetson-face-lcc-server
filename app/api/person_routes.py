"""
person_routes.py - اندپوینت‌های مدیریت پرسنل، ثبت هویت، استخراج ویژگی و جستجوی فارنزیک چهره
"""

import logging
import os
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, status
from pydantic import BaseModel
from sqlalchemy import select, desc, func, delete, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import get_db
from lcc_server.app.models.person import Person, PersonEmbedding
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.event import Event
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.services.embedding_service import embedding_service
from lcc_server.app.services.storage_service import storage_service
from lcc_server.app.services.edge_sync_service import edge_sync_service
from lcc_server.app.services.gallery_sync_service import gallery_sync_service
from lcc_server.app.services.clustering_service import allocate_person_code

logger = logging.getLogger("lcc.person_routes")
router = APIRouter(prefix="/api/v1/persons", tags=["Persons & Biometrics"])


@router.get("/next-code")
async def get_next_person_code(
    watchlist_code: str = Query("STAFF"),
    db: AsyncSession = Depends(get_db)
):
    """دریافت کد پرسنلی یکتا جهت نمایش در فرم ثبت (خواندنی و قفل‌شده)"""
    next_code = await allocate_person_code(db, watchlist_code)
    return {"next_code": next_code}


@router.get("/model-status")
async def get_embedding_model_status(db: AsyncSession = Depends(get_db)):
    """وضعیت زنده مدل‌های تشخیص/شناسایی سرور، تطابق با پیکربندی جتسون، اتصال نود لبه و تعداد صف معوق"""
    base_status = embedding_service.get_status()
    st = await edge_sync_service.check_edge_status(db)
    pending_cnt = await edge_sync_service.count_pending_sync(db)

    edge_connected = st["edge_connected"]
    parity_ok = bool(base_status.get("parity_ok", True)) and bool(base_status.get("models_loaded", True))

    if edge_connected and parity_ok:
        edge_status = "ONLINE"
    elif edge_connected and not parity_ok:
        edge_status = "MODEL_MISMATCH"
    elif not edge_connected and parity_ok:
        edge_status = "EDGE_OFFLINE"
    else:
        edge_status = "MISMATCH_OFFLINE"

    dev_name = st["edge_device_name"]
    dev_ip = st["edge_device_ip"]
    is_local_host = st["edge_is_local"]

    if edge_status == "ONLINE":
        status_label = f"متصل به {dev_name} ({'اجرای محلی' if is_local_host else dev_ip}) • انطباق کامل با پایپ‌لاین"
    elif edge_status == "MODEL_MISMATCH":
        status_label = f"متصل به {dev_name} • هشدار: ناهماهنگی مدل سرور با جتسون!"
    elif edge_status == "EDGE_OFFLINE":
        status_label = f"نود {dev_name} آفلاین است • مدل سرور مطابق پیکربندی محلی آماده"
    else:
        status_label = f"نود {dev_name} آفلاین + ناهماهنگی مدل سرور و پیکربندی!"

    base_status.update({
        "edge_connected": edge_connected,
        "edge_status": edge_status,
        "edge_devices_online": st["online_devices_count"],
        "edge_device_id": st["edge_device_id"],
        "edge_device_name": dev_name,
        "edge_device_ip": dev_ip,
        "edge_is_local": is_local_host,
        "gateway_reachable": st["gateway_reachable"],
        "gateway_url": st["gateway_url"],
        "deepstream_fps": st["deepstream_fps"],
        "gpu_temp": st["gpu_temp"],
        "parity_ok": parity_ok,
        "pending_sync_count": pending_cnt,
        "status_label": status_label,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    })
    return base_status


@router.post("/sync-gallery")
async def sync_jetson_gallery(db: AsyncSession = Depends(get_db)):
    """همگام‌سازی واقعی و دوطرفه گالری پرسنل سرور با FAISS جتسون (در حالت آفلاین خطا می‌دهد)"""
    res = await gallery_sync_service.sync_bidirectional_with_edge(db)
    if res.get("status") == "offline":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=res.get("message", "نود جتسون آفلاین است! همگام‌سازی گالری هنگام قطع ارتباط امکان‌پذیر نیست.")
        )
    return res


@router.post("/enroll")
async def enroll_person(
    full_name: str = Form(...),
    person_code: Optional[str] = Form(None),
    department: Optional[str] = Form(None),
    job_title: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    watchlist_code: str = Form("WHITELIST"),
    notes: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    snapshot_path: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db)
):
    """
    ثبت پرسنل جدید به دو روش:
    ۱. آپلود فایل تصویر رسمی (Mode A)
    ۲. انتخاب کراپ چهره از روی ترددهای زنده سامانه (Mode B)
    سپس استخراج بردار ویژگی ۵۱۲ بعدی با پایپ‌لاین رسمی جتسون و همگام‌سازی آنی با FAISS لبه.
    """
    full_name = full_name.strip()
    person_code = person_code.strip() if person_code else ""
    wl_target = (watchlist_code or "STAFF").strip().upper()
    if wl_target == "WHITELIST":
        wl_target = "STAFF"

    # ۱. تولید و اعتبارسنجی کد یکتای پرسنلی/امنیتی (بدون تداخل با کدهای گالری پایه و هم‌خوان با لیست سیاه)
    if (
        not person_code
        or person_code == "AUTO"
        or (wl_target == "BLACKLIST" and person_code.upper().startswith("PRS-"))
    ):
        person_code = await allocate_person_code(db, wl_target)
    else:
        existing = await db.execute(
            select(Person).where(func.lower(Person.person_code) == person_code.lower())
        )
        if existing.scalar_one_or_none():
            person_code = await allocate_person_code(db, wl_target)

    # ۲. دریافت بایت‌های تصویر (از فایل آپلودی یا مسیر کراپ تردد)
    image_bytes = None
    if file and file.filename:
        image_bytes = await file.read()
    elif snapshot_path:
        clean_path = snapshot_path.strip().lstrip("/").replace("storage/", "")
        disk_path = settings.STORAGE_DIR / clean_path
        if disk_path.exists():
            with open(disk_path, "rb") as f:
                image_bytes = f.read()
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"فایل کراپ تردد در مسیر '{snapshot_path}' یافت نشد."
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ارائه تصویر چهره الزامی است (آپلود فایل یا انتخاب کراپ تردد)."
        )

    # ۳. استخراج ویژگی ۵۱۲ بعدی با همان پایپ‌لاین جتسون
    emb, meta = embedding_service.extract_from_image_bytes(image_bytes)
    if emb is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="هیچ چهره معتبری در تصویر ارسالی جهت استخراج ویژگی بیومتریک شناسایی نشد."
        )

    # ۴. تعیین لیست مراقبت (Watchlist) - پیش‌فرض ایمن همیشه STAFF است
    wl_res = await db.execute(select(Watchlist).where(Watchlist.code == wl_target))
    watchlist = wl_res.scalar_one_or_none()
    if not watchlist:
        wl_res = await db.execute(select(Watchlist).where(Watchlist.code == "STAFF"))
        watchlist = wl_res.scalar_one_or_none()
    watchlist_id = watchlist.id if watchlist else 3
    effective_wl_code = watchlist.code if watchlist else "STAFF"

    # ۵. ذخیره عکس رسمی در گالری
    avatar_rel_path = storage_service.save_person_avatar(person_code, image_bytes)

    # ۶. ثبت در جدول persons
    person = Person(
        person_code=person_code,
        full_name=full_name,
        department=department,
        job_title=job_title,
        phone=phone,
        watchlist_id=watchlist_id,
        avatar_path=avatar_rel_path,
        notes=notes,
        is_active=True
    )
    db.add(person)
    await db.flush()

    # ۷. ذخیره بردار خام در جدول person_embeddings
    emb_record = PersonEmbedding(
        person_id=person.id,
        embedding_vector=emb.astype(np.float32).tobytes(),
        photo_path=avatar_rel_path,
        quality_score=meta.get("confidence", 0.95)
    )
    db.add(emb_record)
    await db.commit()
    await db.refresh(person)

    # ۸. همگام‌سازی پویا با ایندکس FAISS جتسون (یا ثبت در صف انتظار در صورت آفلاین بودن جتسون)
    sync_result = {}
    try:
        sync_result = await edge_sync_service.sync_or_queue_upsert(
            session=db,
            person_name=full_name,
            person_code=person_code,
            vectors_512=emb,
            watchlist_code=effective_wl_code,
            replace_existing=True,
        )
        await db.commit()
    except Exception as e:
        logger.error(f"Edge sync failed during enrollment: {e}")
        sync_result = {"synced": False, "queued": False, "error": str(e)}

    return {
        "status": "success",
        "message": (
            f"پرسنل '{full_name}' با موفقیت در سیستم ثبت و به جتسون همگام‌سازی شد."
            if sync_result.get("synced")
            else f"پرسنل '{full_name}' در دیتابیس سرور ثبت شد (نود جتسون آفلاین است؛ پس از اتصال همگام می‌شود)."
        ),
        "person": {
            "id": person.id,
            "person_code": person.person_code,
            "full_name": person.full_name,
            "department": person.department,
            "watchlist": effective_wl_code,
            "avatar_url": f"/storage/{avatar_rel_path}",
            "embedding_dim": len(emb),
            "edge_sync": sync_result
        }
    }


@router.get("")
async def list_persons(
    search: Optional[str] = Query(None),
    watchlist_code: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db)
):
    """دریافت فهرست افراد ثبت‌شده با قابلیت جستجو و فیلتر بر اساس لیست و بخش"""
    stmt = select(Person).options(selectinload(Person.watchlist)).order_by(desc(Person.created_at))

    if search:
        search_filter = f"%{search.strip()}%"
        stmt = stmt.where((Person.full_name.ilike(search_filter)) | (Person.person_code.ilike(search_filter)))

    if department:
        stmt = stmt.where(Person.department.ilike(f"%{department.strip()}%"))

    if watchlist_code:
        stmt = stmt.join(Person.watchlist).where(Watchlist.code == watchlist_code.upper())

    stmt = stmt.limit(limit).offset(offset)
    res = await db.execute(stmt)
    persons = res.scalars().all()

    return [
        {
            "id": p.id,
            "person_code": p.person_code,
            "full_name": p.full_name,
            "department": p.department,
            "job_title": p.job_title,
            "phone": p.phone,
            "is_active": p.is_active,
            "watchlist_code": p.watchlist.code if p.watchlist else "WHITELIST",
            "watchlist_name": p.watchlist.name if p.watchlist else "پرسنل مجاز",
            "watchlist_color": p.watchlist.color_hex if p.watchlist else "#10b981",
            "avatar_url": f"/storage/{p.avatar_path}" if p.avatar_path else None,
            "total_sightings": p.total_sightings,
            "last_seen_cam": p.last_seen_cam,
            "last_seen_time": p.last_seen_time.isoformat() if p.last_seen_time else None,
            "created_at": p.created_at.strftime("%Y-%m-%d %H:%M") if p.created_at else None
        }
        for p in persons
    ]


@router.get("/{person_id}")
async def get_person_details(person_id: int, db: AsyncSession = Depends(get_db)):
    """دریافت مشخصات کامل فرد همراه با آخرین ترددهای ثبت‌شده"""
    res = await db.execute(
        select(Person).options(selectinload(Person.watchlist)).where(Person.id == person_id)
    )
    person = res.scalar_one_or_none()
    if not person:
        raise HTTPException(status_code=404, detail="پرسنل مورد نظر یافت نشد.")

    # دریافت ۱۰ تردد اخیر فرد
    ev_res = await db.execute(
        select(Event).where(Event.person_id == person.id).order_by(desc(Event.timestamp)).limit(10)
    )
    recent_events = ev_res.scalars().all()

    return {
        "id": person.id,
        "person_code": person.person_code,
        "full_name": person.full_name,
        "department": person.department,
        "job_title": person.job_title,
        "phone": person.phone,
        "notes": person.notes,
        "is_active": person.is_active,
        "watchlist_code": person.watchlist.code if person.watchlist else "WHITELIST",
        "watchlist_color": person.watchlist.color_hex if person.watchlist else "#10b981",
        "avatar_url": f"/storage/{person.avatar_path}" if person.avatar_path else None,
        "total_sightings": person.total_sightings,
        "last_seen_cam": person.last_seen_cam,
        "last_seen_time": person.last_seen_time.isoformat() if person.last_seen_time else None,
        "recent_sightings": [
            {
                "id": ev.id,
                "timestamp": ev.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                "camera_code": ev.camera_code,
                "confidence": int(round(ev.confidence * 100)),
                "snapshot_url": f"/storage/{ev.snapshot_path}" if ev.snapshot_path else None
            }
            for ev in recent_events
        ]
    }


class PersonUpdateRequest(BaseModel):
    full_name: str
    department: Optional[str] = None
    job_title: Optional[str] = None
    phone: Optional[str] = None
    watchlist_code: Optional[str] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None


@router.put("/{person_id}")
async def update_person(
    person_id: int,
    payload: PersonUpdateRequest,
    db: AsyncSession = Depends(get_db)
):
    """ویرایش مشخصات پرسنل، بخش سازمانی و لیست مراقبت (شناسه یکتا غیرقابل تغییر است)"""
    res = await db.execute(
        select(Person)
        .options(selectinload(Person.watchlist), selectinload(Person.embeddings))
        .where(Person.id == person_id)
    )
    person = res.scalar_one_or_none()
    if not person:
        raise HTTPException(status_code=404, detail="پرسنل مورد نظر یافت نشد.")

    new_name = (payload.full_name or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="نام و نام خانوادگی نمی‌تواند خالی باشد.")

    old_name = person.full_name
    old_wl_code = person.watchlist.code if person.watchlist else ""
    old_active = bool(person.is_active)

    new_wl_code = old_wl_code
    if payload.watchlist_code is not None:
        wl_target = payload.watchlist_code.strip().upper()
        wl_res = await db.execute(select(Watchlist).where(Watchlist.code == wl_target))
        wl_obj = wl_res.scalar_one_or_none()
        if not wl_obj:
            raise HTTPException(status_code=400, detail=f"لیست مراقبت '{wl_target}' معتبر نیست.")
        person.watchlist_id = wl_obj.id
        new_wl_code = wl_obj.code

    person.full_name = new_name
    if payload.department is not None:
        person.department = payload.department.strip() or None
    if payload.job_title is not None:
        person.job_title = payload.job_title.strip() or None
    if payload.phone is not None:
        person.phone = payload.phone.strip() or None
    if payload.notes is not None:
        person.notes = payload.notes.strip() or None
    if payload.is_active is not None:
        person.is_active = bool(payload.is_active)

    # همگام‌سازی نام نمایشی در تمام رویدادهای تاریخی مرتبط با این شخص (بر پایه person_id / شناسه یکتا)
    if new_name != old_name:
        await db.execute(
            update(Event).where(Event.person_id == person_id).values(person_name=new_name)
        )

    await db.commit()
    res_ref = await db.execute(
        select(Person)
        .options(selectinload(Person.watchlist))
        .execution_options(populate_existing=True)
        .where(Person.id == person_id)
    )
    updated = res_ref.scalar_one()

    # همگام‌سازی توکن/وضعیت فعال با FAISS جتسون (آنلاین یا صف آفلاین)
    base_code = updated.person_code[4:].strip() if updated.person_code.upper().startswith("BLK-") else updated.person_code
    new_token = edge_sync_service.canonical_identity_token(updated.person_code, updated.full_name, new_wl_code)
    candidate_old = [updated.person_code, base_code, f"BLK-{base_code}", old_name]
    sync_res: Dict[str, Any] = {"synced": False}

    if old_active and not bool(updated.is_active):
        sync_res = await edge_sync_service.sync_or_queue_remove(db, candidate_old, person_code=updated.person_code)
    elif not old_active and bool(updated.is_active):
        valid_vecs = [
            np.frombuffer(em.embedding_vector, dtype=np.float32)
            for em in (person.embeddings or [])
            if em.embedding_vector and len(em.embedding_vector) == 2048
        ]
        if valid_vecs:
            sync_res = await edge_sync_service.sync_or_queue_upsert(
                session=db,
                person_name=updated.full_name,
                person_code=updated.person_code,
                vectors_512=valid_vecs[-1],
                watchlist_code=new_wl_code,
                replace_existing=True,
                replace_tokens=candidate_old,
            )
    elif old_wl_code != new_wl_code:
        sync_res = await edge_sync_service.sync_or_queue_rename(
            db, candidate_old, new_token, person_code=updated.person_code
        )
    await db.commit()

    return {
        "status": "success",
        "message": f"اطلاعات '{updated.full_name}' با موفقیت ویرایش شد.",
        "edge_sync": sync_res,
        "person": {
            "id": updated.id,
            "person_code": updated.person_code,
            "full_name": updated.full_name,
            "department": updated.department,
            "job_title": updated.job_title,
            "phone": updated.phone,
            "notes": updated.notes,
            "is_active": updated.is_active,
            "watchlist_code": updated.watchlist.code if updated.watchlist else "STAFF",
            "watchlist_name": updated.watchlist.name if updated.watchlist else "پرسنل رسمی",
            "watchlist_color": updated.watchlist.color_hex if updated.watchlist else "#10b981",
            "avatar_url": f"/storage/{updated.avatar_path}" if updated.avatar_path else None,
            "total_sightings": updated.total_sightings,
            "last_seen_cam": updated.last_seen_cam,
            "last_seen_time": updated.last_seen_time.isoformat() if updated.last_seen_time else None,
        }
    }


@router.delete("/{person_id}")
async def delete_person(person_id: int, db: AsyncSession = Depends(get_db)):
    """حذف پرسنل از پایگاه داده LCC و پاک‌سازی هماهنگ بردار از ایندکس FAISS جتسون"""
    res = await db.execute(select(Person).where(Person.id == person_id))
    person = res.scalar_one_or_none()
    if not person:
        raise HTTPException(status_code=404, detail="پرسنل یافت نشد.")

    code_to_remove = person.person_code
    name_to_remove = person.full_name

    # بازگرداندن خوشه‌های ناشناس متناظر به حالت اولیه (ناشناس / غیر ارتقایافته)
    cl_stmt = select(AnonymousCluster).where(AnonymousCluster.converted_person_id == person.id)
    cl_res = await db.execute(cl_stmt)
    linked_clusters = cl_res.scalars().all()
    for cl in linked_clusters:
        cl.is_identified = False
        cl.converted_person_id = None

    await db.delete(person)
    await db.commit()

    # حذف هماهنگ از گالری جتسون بر اساس کد پرسنلی و نام فرد (یا صف آفلاین)
    base_code = code_to_remove[4:].strip() if code_to_remove.upper().startswith("BLK-") else code_to_remove
    sync_res = await edge_sync_service.sync_or_queue_remove(
        db,
        [code_to_remove, base_code, f"BLK-{base_code}", name_to_remove],
        person_code=code_to_remove,
    )
    await db.commit()

    return {
        "status": "success",
        "message": f"پرسنل '{name_to_remove}' با موفقیت حذف گردید.",
        "edge_sync": sync_res
    }


# ==============================================================================
# بخش جستجوی فارنزیک تک‌باره بر اساس چهره (One-Shot Ephemeral Forensic Search)
# ==============================================================================
def _normalize_512(vec: Optional[np.ndarray]) -> Optional[np.ndarray]:
    """Return L2-normalized 512-D float32 vector if valid and non-zero."""
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size != 512:
        return None
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm < 1e-6:
        return None
    return (arr / norm).astype(np.float32)


@router.post("/search-by-face")
async def search_events_by_face(
    file: Optional[UploadFile] = File(None),
    snapshot_path: Optional[str] = Form(None),
    event_id: Optional[int] = Form(None),
    min_similarity: float = Form(0.42),
    date_from: Optional[str] = Form(None),
    date_to: Optional[str] = Form(None),
    sort_by: str = Form("newest"),
    limit: int = Form(120),
    db: AsyncSession = Depends(get_db)
):
    """
    جستجوی فارنزیک پیشرفته در تاریخچه ترددها:
    - میانگین‌گیری بردار کراپ و امبدینگ ثبت‌شده رویداد (در صورت ارسال event_id)
    - پشتیبانی از فیلتر بازه زمانی (`date_from` تا `date_to`) و مرتب‌سازی (`newest` یا `similarity`)
    - برگرداندن فریم تمیز + کراپ + مختصات کادر + متادیتای کامل + آمار تردد روزانه برای نمودار
    """
    source_event = None
    if event_id is not None:
        ev_res = await db.execute(
            select(Event)
            .options(selectinload(Event.anonymous_cluster))
            .where(Event.id == event_id)
        )
        source_event = ev_res.scalar_one_or_none()

    image_bytes = None
    if file and file.filename:
        image_bytes = await file.read()
    elif snapshot_path:
        snap_str = snapshot_path.strip()
        # Handle synthetic crop endpoint URL or storage relative path transparently
        if snap_str.startswith("/api/v1/events/") and "/face-crop" in snap_str:
            if source_event is None:
                try:
                    eid = int(snap_str.split("/api/v1/events/")[1].split("/")[0])
                    ev_res = await db.execute(
                        select(Event)
                        .options(selectinload(Event.anonymous_cluster))
                        .where(Event.id == eid)
                    )
                    source_event = ev_res.scalar_one_or_none()
                except Exception:
                    source_event = None
            if source_event is not None:
                cluster_av = (
                    source_event.anonymous_cluster.representative_avatar_path
                    if source_event.anonymous_cluster else None
                )
                image_bytes = storage_service.extract_face_crop_bytes(
                    snapshot_path=source_event.snapshot_path,
                    bbox_str=source_event.bbox,
                    raw_metadata=source_event.raw_metadata,
                    cluster_avatar_path=cluster_av,
                )
        else:
            disk_path = storage_service._resolve_safe_storage_file(snap_str)
            if disk_path is not None:
                image_bytes = disk_path.read_bytes()

        if not image_bytes and source_event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"فایل اسنپ‌شات در مسیر '{snapshot_path}' یافت نشد."
            )
    elif source_event is not None:
        cluster_av = (
            source_event.anonymous_cluster.representative_avatar_path
            if source_event.anonymous_cluster else None
        )
        image_bytes = storage_service.extract_face_crop_bytes(
            snapshot_path=source_event.snapshot_path,
            bbox_str=source_event.bbox,
            raw_metadata=source_event.raw_metadata,
            cluster_avatar_path=cluster_av,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="تصویر چهره جهت جستجو الزامی است (آپلود فایل یا انتخاب کراپ تردد)."
        )

    crop_emb = None
    meta: Dict[str, Any] = {}
    if image_bytes:
        raw_crop_emb, meta = embedding_service.extract_from_image_bytes(image_bytes)
        crop_emb = _normalize_512(raw_crop_emb)

    src_emb = None
    if source_event is not None and source_event.embedding_vector:
        try:
            src_emb = _normalize_512(np.frombuffer(source_event.embedding_vector, dtype=np.float32))
        except Exception:
            src_emb = None

    fusion_mode = "crop_only"
    vector_agreement = None
    if crop_emb is not None and src_emb is not None:
        vector_agreement = round(float(np.dot(crop_emb, src_emb)), 4)
        fused = _normalize_512(crop_emb + src_emb)
        query_emb = fused if fused is not None else crop_emb
        fusion_mode = "crop+event_avg"
    elif crop_emb is not None:
        query_emb = crop_emb
        fusion_mode = "crop_only"
    elif src_emb is not None:
        query_emb = src_emb
        fusion_mode = "event_only"
        meta = {
            "method": "event_embedding_fallback",
            "confidence": 1.0,
        }
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="هیچ چهره‌ای در تصویر ورودی جهت جستجوی بیومتریک شناسایی نشد."
        )

    # تجزیه فیلتر اختیاری بازه تاریخ
    start_dt: Optional[datetime] = None
    end_dt: Optional[datetime] = None
    if date_from and date_from.strip():
        try:
            start_dt = datetime.fromisoformat(date_from.strip()[:10])
        except Exception:
            start_dt = None
    if date_to and date_to.strip():
        try:
            end_dt = datetime.fromisoformat(date_to.strip()[:10]) + timedelta(days=1)
        except Exception:
            end_dt = None

    # بازیابی رویدادهای دارای وکتور بیومتریک از دیتابیس با متادیتای کامل
    stmt = (
        select(Event)
        .options(
            selectinload(Event.camera),
            selectinload(Event.anonymous_cluster),
            selectinload(Event.person).selectinload(Person.watchlist),
        )
        .where(Event.embedding_vector.isnot(None))
        .order_by(desc(Event.timestamp))
    )
    if start_dt is not None:
        stmt = stmt.where(Event.timestamp >= start_dt)
    if end_dt is not None:
        stmt = stmt.where(Event.timestamp < end_dt)
    stmt = stmt.limit(3000)

    res = await db.execute(stmt)
    candidate_events = res.scalars().all()

    matches = []
    daily_buckets: Dict[str, List[float]] = defaultdict(list)
    cam_buckets: Dict[str, int] = defaultdict(int)

    for ev in candidate_events:
        try:
            ev_emb = _normalize_512(np.frombuffer(ev.embedding_vector, dtype=np.float32))
            if ev_emb is None:
                continue
            sim = float(np.dot(query_emb, ev_emb))
            if sim < min_similarity:
                continue

            bbox_list = storage_service.parse_bbox_list(ev.bbox, ev.raw_metadata)
            frame_w, frame_h = storage_service.extract_frame_size(ev.raw_metadata)
            cluster_av = ev.anonymous_cluster.representative_avatar_path if ev.anonymous_cluster else None
            crop_url = storage_service.resolve_event_crop_url(
                event_id=ev.id,
                snapshot_path=ev.snapshot_path,
                raw_metadata=ev.raw_metadata,
                bbox_list=bbox_list,
                cluster_avatar_path=cluster_av,
            )
            full_url = f"/storage/{ev.snapshot_path}" if ev.snapshot_path else None
            raw_url = storage_service.resolve_event_raw_url(ev.snapshot_path, ev.raw_metadata)

            wl_code = ev.recognition_status or "UNKNOWN"
            wl_name = "ناشناس" if wl_code == "UNKNOWN" else wl_code
            wl_color = "#f59e0b"
            p_code = "-"
            dept = "عمومی"
            p_avatar = None
            live_name = (ev.person.full_name if ev.person else None) or ev.person_name or "ناشناس"

            if ev.person:
                p_code = ev.person.person_code
                dept = ev.person.department or "عمومی"
                p_avatar = f"/storage/{ev.person.avatar_path}" if ev.person.avatar_path else None
                if ev.person.watchlist:
                    wl_code = ev.person.watchlist.code
                    wl_name = ev.person.watchlist.name
                    wl_color = ev.person.watchlist.color_hex
            elif ev.anonymous_cluster:
                p_code = ev.anonymous_cluster.cluster_id
                dept = "خوشه موقت"

            date_str = ev.timestamp.strftime("%Y-%m-%d")
            time_str = ev.timestamp.strftime("%H:%M:%S")
            cam_label = ev.camera.name if ev.camera else ev.camera_code

            daily_buckets[date_str].append(sim)
            cam_buckets[cam_label] += 1

            matches.append({
                "event_id": ev.id,
                "similarity": round(sim, 3),
                "similarity_percent": int(round(sim * 100)),
                "timestamp": f"{date_str} {time_str}",
                "date_str": date_str,
                "time_str": time_str,
                "camera_code": ev.camera_code,
                "camera_name": cam_label,
                "person_id": ev.person_id,
                "person_code": p_code,
                "person_name": live_name,
                "person_avatar": p_avatar,
                "department": dept,
                "watchlist_code": wl_code,
                "watchlist_name": wl_name,
                "watchlist_color": wl_color,
                "recognition_status": ev.recognition_status,
                "confidence": int(round(ev.confidence * 100)),
                "quality_score": int(round(ev.quality_score * 100)),
                "spoof_score": round(float(ev.spoof_score or 0.0), 2),
                "dwell_seconds": int(round(ev.dwell_seconds or 0.0)),
                "track_id": ev.track_id,
                "snapshot_url": raw_url or full_url,
                "raw_snapshot_url": raw_url or full_url,
                "full_snapshot_url": full_url,
                "crop_url": crop_url,
                "bbox": bbox_list,
                "frame_width": frame_w or None,
                "frame_height": frame_h or None,
            })
        except Exception:
            continue

    # مرتب‌سازی بر اساس انتخاب کاربر (جدیدترین تردد یا بیشترین شباهت)
    sort_key = (sort_by or "newest").strip().lower()
    if sort_key == "similarity":
        matches.sort(key=lambda x: (x["similarity"], x["timestamp"]), reverse=True)
    else:
        matches.sort(key=lambda x: x["timestamp"], reverse=True)

    safe_limit = max(1, min(int(limit or 120), 500))
    top_matches = matches[:safe_limit]

    daily_counts = [
        {
            "date": d,
            "count": len(sims),
            "avg_similarity": int(round((sum(sims) / len(sims)) * 100)),
            "max_similarity": int(round(max(sims) * 100)),
        }
        for d, sims in sorted(daily_buckets.items(), key=lambda kv: kv[0])
    ]
    by_camera = [
        {"camera_name": cam_n, "count": cnt}
        for cam_n, cnt in sorted(cam_buckets.items(), key=lambda kv: kv[1], reverse=True)
    ]
    all_ts_sorted = sorted((m["timestamp"] for m in matches))
    avg_sim_pct = (
        int(round((sum(m["similarity"] for m in matches) / len(matches)) * 100))
        if matches else 0
    )

    # پاک‌سازی و امحای کامل بردار موقت از حافظه RAM
    del query_emb
    if image_bytes is not None:
        del image_bytes

    return {
        "status": "success",
        "total_scanned_events": len(candidate_events),
        "total_matches_found": len(matches),
        "matches": top_matches,
        "summary": {
            "total_matches": len(matches),
            "unique_days": len(daily_counts),
            "latest_timestamp": all_ts_sorted[-1] if all_ts_sorted else None,
            "first_timestamp": all_ts_sorted[0] if all_ts_sorted else None,
            "avg_similarity_percent": avg_sim_pct,
            "top_camera": by_camera[0]["camera_name"] if by_camera else "-",
            "daily_counts": daily_counts,
            "by_camera": by_camera,
        },
        "query_face_info": {
            "detection_method": meta.get("method"),
            "confidence": meta.get("confidence"),
            "fusion_mode": fusion_mode,
            "embedding_fusion": fusion_mode == "crop+event_avg",
            "vector_agreement": vector_agreement,
            "source_event_id": source_event.id if source_event else None,
        }
    }

