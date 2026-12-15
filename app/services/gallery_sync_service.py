"""
gallery_sync_service.py - سرویس همگام‌سازی دوطرفه گالری چهره جتسون و پایگاه داده LCC
"""

import json
import logging
import os
import shutil
from pathlib import Path
from typing import Dict, Any, List, Optional, Set

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.person import Person, PersonEmbedding
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.services.embedding_service import embedding_service
from lcc_server.app.services.edge_sync_service import edge_sync_service

logger = logging.getLogger("lcc.gallery_sync")

_DEFAULT_JETSON_ROOT = Path(__file__).resolve().parent.parent.parent.parent
JETSON_ROOT = Path(os.getenv("JETSON_PIPELINE_DIR", str(_DEFAULT_JETSON_ROOT)))
GALERY_DIR = JETSON_ROOT / "galery"
GALERY_PLUS_DIR = JETSON_ROOT / "galery_plus"
FACE_META_PATH = JETSON_ROOT / "face_tracking" / "face_meta.json"
FACE_INDEX_PATH = JETSON_ROOT / "face_tracking" / "face_index.bin"

# Optional mapping from edge folder tokens to personnel metadata.
# Load from LCC_METADATA_MAP_FILE, storage/gallery_metadata_map.json, or gallery_id_mapping.json.
JETSON_METADATA_MAP: Dict[str, Dict[str, str]] = {}

_LOCAL_META_MAP = Path(
    os.getenv("LCC_METADATA_MAP_FILE", str(settings.STORAGE_DIR / "gallery_metadata_map.json"))
)
if _LOCAL_META_MAP.is_file():
    try:
        with open(_LOCAL_META_MAP, "r", encoding="utf-8") as _f:
            _loaded_meta = json.load(_f)
            if isinstance(_loaded_meta, dict):
                JETSON_METADATA_MAP.update(_loaded_meta)
    except Exception as _e:
        logger.warning(f"Failed to load {_LOCAL_META_MAP}: {_e}")

ID_MAPPING_FILE = JETSON_ROOT / "face_tracking" / "gallery_id_mapping.json"
if ID_MAPPING_FILE.exists():
    try:
        with open(ID_MAPPING_FILE, "r", encoding="utf-8") as _f:
            _loaded_id_map = json.load(_f)
            for _nid, _meta in _loaded_id_map.items():
                JETSON_METADATA_MAP[_nid] = _meta
    except Exception as _e:
        logger.warning(f"Failed to load gallery_id_mapping.json: {_e}")


class GallerySyncService:
    @classmethod
    async def sync_jetson_gallery_to_lcc(
        cls,
        db: AsyncSession,
        allowed_edge_tokens: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """
        اسکن گالری محلی `./galery` و همگام‌سازی اولیه با دیتابیس LCC.
        در حالت همگام‌سازی آنلاین (`allowed_edge_tokens` مشخص)، فقط افرادی که هنوز در FAISS جتسون حضور دارند
        وارد می‌شوند تا افراد حذف‌شده دوباره برنگردند.
        """
        logger.info("🔄 Starting Jetson Gallery synchronization to LCC...")

        # بارگذاری لیست‌های مراقبت
        wl_stmt = select(Watchlist)
        wl_res = await db.execute(wl_stmt)
        watchlists = {w.code.upper(): w.id for w in wl_res.scalars().all()}
        staff_wl_id = watchlists.get("STAFF", 3)
        vip_wl_id = watchlists.get("VIP", 2)
        contractor_wl_id = watchlists.get("CONTRACTOR", 4)
        blacklist_wl_id = watchlists.get("BLACKLIST", 1)

        wl_id_map = {
            "VIP": vip_wl_id,
            "STAFF": staff_wl_id,
            "WHITELIST": staff_wl_id,
            "CONTRACTOR": contractor_wl_id,
            "BLACKLIST": blacklist_wl_id
        }

        # بررسی وجود پوشه گالری محلی (در استقرار سرور مجزا ممکن است وجود نداشته باشد)
        if not GALERY_DIR.exists():
            logger.info(f"Local gallery directory '{GALERY_DIR}' absent (remote edge deployment).")
            return {"status": "success", "synced_count": 0, "new_count": 0, "updated_count": 0, "errors": []}

        synced_count = 0
        new_count = 0
        updated_count = 0
        errors = []

        # اطمینان از وجود پوشه مقصد در استوریج سرور
        settings.GALLERY_DIR.mkdir(parents=True, exist_ok=True)

        allowed_lower = {t.lower() for t in allowed_edge_tokens} if allowed_edge_tokens is not None else None

        for person_folder in sorted(GALERY_DIR.iterdir()):
            if not person_folder.is_dir():
                continue

            person_key = person_folder.name
            if allowed_lower is not None and person_key.lower() not in allowed_lower and f"blk-{person_key.lower()}" not in allowed_lower:
                continue
            
            # یافتن فایل عکس پرسنل
            img_candidates = list(person_folder.glob("*.jpg")) + list(person_folder.glob("*.png")) + list(person_folder.glob("*.jpeg"))
            if not img_candidates:
                # جستجو در galery_plus
                plus_folder = GALERY_PLUS_DIR / person_key
                if plus_folder.exists():
                    img_candidates = list(plus_folder.glob("01_original.jpg")) + list(plus_folder.glob("*.jpg"))

            if not img_candidates:
                logger.warning(f"No image found for person '{person_key}'")
                continue

            source_img = img_candidates[0]
            
            # ذخیره در پوشه استاندارد LCC: storage/gallery/{person_key}/avatar.jpg
            target_person_dir = settings.GALLERY_DIR / person_key
            target_person_dir.mkdir(parents=True, exist_ok=True)
            target_avatar = target_person_dir / "avatar.jpg"
            
            try:
                shutil.copy2(source_img, target_avatar)
                avatar_rel_path = f"gallery/{person_key}/avatar.jpg"
            except Exception as e:
                logger.error(f"Failed to copy image for {person_key}: {e}")
                errors.append(f"{person_key}: {str(e)}")
                continue

            # استخراج اطلاعات سازمانی یا مقادیر پیش‌فرض
            meta = JETSON_METADATA_MAP.get(person_key, {
                "full_name": person_key,
                "department": "عمومی",
                "job_title": "پرسنل",
                "watchlist": "STAFF",
                "notes": "همگام‌سازی خودکار از گالری جتسون"
            })

            wl_id = wl_id_map.get(meta.get("watchlist", "STAFF"), staff_wl_id)

            # بررسی وجود در دیتابیس
            stmt = select(Person).where(Person.person_code == person_key)
            res = await db.execute(stmt)
            person = res.scalar_one_or_none()

            with open(target_avatar, "rb") as f:
                img_bytes = f.read()

            if person is None:
                # درج پرسنل جدید
                person = Person(
                    person_code=person_key,
                    full_name=meta["full_name"],
                    department=meta["department"],
                    job_title=meta["job_title"],
                    phone=meta.get("phone", None),
                    watchlist_id=wl_id,
                    avatar_path=avatar_rel_path,
                    notes=meta.get("notes", ""),
                    is_active=True
                )
                db.add(person)
                await db.flush()
                new_count += 1

                # استخراج و ذخیره بردار بیومتریک ۵۱۲ بعدی
                try:
                    emb, emb_meta = embedding_service.extract_from_image_bytes(img_bytes)
                    if emb is not None:
                        emb_record = PersonEmbedding(
                            person_id=person.id,
                            embedding_vector=emb.astype(np.float32).tobytes(),
                            photo_path=avatar_rel_path,
                            quality_score=emb_meta.get("confidence", 0.95)
                        )
                        db.add(emb_record)
                except Exception as ex:
                    logger.warning(f"Could not extract embedding for {person_key}: {ex}")

            else:
                # حفظ ویرایش‌های کاربر در بانک پرسنل؛ فقط فیلدهای خالی یا مسیر آواتار تکمیل شوند
                if not person.avatar_path:
                    person.avatar_path = avatar_rel_path
                if not person.full_name:
                    person.full_name = meta["full_name"]
                if not person.department:
                    person.department = meta["department"]
                if not person.job_title:
                    person.job_title = meta["job_title"]
                if not person.watchlist_id:
                    person.watchlist_id = wl_id
                if not person.notes:
                    person.notes = meta.get("notes", "")
                updated_count += 1

                # اطمینان از وجود بردار
                emb_stmt = select(PersonEmbedding).where(PersonEmbedding.person_id == person.id).limit(1)
                emb_res = await db.execute(emb_stmt)
                if not emb_res.scalars().first():
                    try:
                        emb, emb_meta = embedding_service.extract_from_image_bytes(img_bytes)
                        if emb is not None:
                            emb_record = PersonEmbedding(
                                person_id=person.id,
                                embedding_vector=emb.astype(np.float32).tobytes(),
                                photo_path=avatar_rel_path,
                                quality_score=emb_meta.get("confidence", 0.95)
                            )
                            db.add(emb_record)
                    except Exception as ex:
                        logger.warning(f"Embedding extract error for {person_key}: {ex}")

            synced_count += 1

        await db.commit()
        logger.info(f"✅ Gallery Sync Complete: {synced_count} total, {new_count} new, {updated_count} updated.")

        return {
            "status": "success",
            "synced_count": synced_count,
            "new_count": new_count,
            "updated_count": updated_count,
            "errors": errors
        }

    @classmethod
    async def sync_bidirectional_with_edge(cls, db: AsyncSession) -> Dict[str, Any]:
        """
        همگام‌سازی واقعی دوطرفه بین دیتابیس سرور LCC و ایندکس FAISS نود جتسون:
        ۱. بررسی برخط بودن واقعی جتسون (در حالت آفلاین هیچ تغییر جعلی اعمال نمی‌شود و خطای شفاف برمی‌گرداند).
        ۲. تخلیه صف عملیات‌های معوق (pending_edge_sync).
        ۳. هم‌ترازی دوطرفه پرسنل فعال سرور و توکن‌های فعال جتسون (پوش افراد غایب و حذف افراد غیرفعال).
        """
        st = await edge_sync_service.check_edge_status(db)
        if not st["edge_connected"]:
            pending_cnt = await edge_sync_service.count_pending_sync(db)
            return {
                "status": "offline",
                "synced": False,
                "edge_connected": False,
                "pending_count": pending_cnt,
                "edge_device_name": st["edge_device_name"],
                "message": (
                    f"نود {st['edge_device_name']} آفلاین است! همگام‌سازی گالری هنگام قطع ارتباط امکان‌پذیر نیست."
                    + (f" ({pending_cnt} تغییر در صف انتظار اتصال باقی مانده است)" if pending_cnt else "")
                ),
            }

        # ۱. تخلیه صف معوق پیش از تطبیق نهایی
        flush_res = await edge_sync_service.flush_pending_sync(db, edge_status=st)

        # ۲. دریافت فهرست فعلی توکن‌های FAISS از جتسون
        edge_info = await edge_sync_service.fetch_edge_gallery_info(edge_status=st)
        edge_tokens = set(edge_info.get("tokens", [])) if edge_info else None

        # ۳. واردسازی فایل‌های جدید گالری محلی (فقط موارد موجود در FAISS زنده در حالت هم‌مکان)
        import_res = await cls.sync_jetson_gallery_to_lcc(db, allowed_edge_tokens=edge_tokens)

        # ۴. هم‌ترازی افراد ثبت‌شده سرور با ایندکس FAISS جتسون
        p_res = await db.execute(
            select(Person).options(
                selectinload(Person.watchlist),
                selectinload(Person.embeddings),
            )
        )
        all_persons = p_res.scalars().all()

        pushed_to_edge = 0
        removed_from_edge = 0
        edge_tokens_lower = {t.lower() for t in edge_tokens} if edge_tokens is not None else set()

        for person in all_persons:
            wl_code = person.watchlist.code if person.watchlist else "STAFF"
            canonical_tok = edge_sync_service.canonical_identity_token(person.person_code, person.full_name, wl_code)
            alt_tokens = [
                canonical_tok,
                person.person_code,
                f"BLK-{person.person_code}",
                person.full_name,
            ]
            in_edge = (canonical_tok.lower() in edge_tokens_lower) if edge_tokens is not None else False

            if not person.is_active:
                if edge_tokens is None or any(t.lower() in edge_tokens_lower for t in alt_tokens if t):
                    rm = await edge_sync_service.sync_or_queue_remove(db, alt_tokens, person_code=person.person_code)
                    if rm.get("removed"):
                        removed_from_edge += 1
                continue

            # جمع‌آوری معتبرترین بردار ۵۱۲ بعدی ثبت‌شده برای این فرد
            valid_vecs: List[np.ndarray] = []
            for emb in (person.embeddings or []):
                if emb.embedding_vector and len(emb.embedding_vector) == 2048:
                    arr = np.frombuffer(emb.embedding_vector, dtype=np.float32).copy()
                    n = float(np.linalg.norm(arr))
                    if n > 1e-6:
                        valid_vecs.append(arr / n)

            if valid_vecs and not in_edge:
                # آخرین بردار شامل ترکیب میانگین‌گیری‌های اخیر است
                push_res = await edge_sync_service.sync_or_queue_upsert(
                    session=db,
                    person_name=person.full_name,
                    person_code=person.person_code,
                    vectors_512=[valid_vecs[-1]],
                    watchlist_code=wl_code,
                    replace_existing=True,
                    replace_tokens=alt_tokens,
                )
                if push_res.get("synced"):
                    pushed_to_edge += 1
                if edge_tokens is not None:
                    edge_tokens.add(canonical_tok)
                    edge_tokens_lower.add(canonical_tok.lower())

        await db.commit()
        after_info = await edge_sync_service.fetch_edge_gallery_info(edge_status=st)
        pending_after = await edge_sync_service.count_pending_sync(db)

        return {
            "status": "success",
            "synced": True,
            "edge_connected": True,
            "edge_device_name": st["edge_device_name"],
            "flushed_pending": flush_res.get("flushed", 0),
            "pushed_to_edge": pushed_to_edge,
            "removed_from_edge": removed_from_edge,
            "synced_count": import_res.get("synced_count", 0) or len([p for p in all_persons if p.is_active]),
            "new_count": import_res.get("new_count", 0),
            "updated_count": import_res.get("updated_count", 0),
            "edge_total_embeddings": (after_info or {}).get("total_embeddings", 0),
            "edge_unique_tokens": (after_info or {}).get("unique_tokens_count", 0),
            "pending_count": pending_after,
            "errors": import_res.get("errors", []),
        }


gallery_sync_service = GallerySyncService()

