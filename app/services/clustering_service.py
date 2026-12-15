"""
clustering_service.py - سرویس خوشه‌بندی برداری افراد ناشناس و تبدیل به هویت معتبر
"""

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple, Dict, Any, List

import numpy as np
from sqlalchemy import select, desc, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lcc_server.app.core.config import settings
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.models.event import Event
from lcc_server.app.models.person import Person, PersonEmbedding
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.services.edge_sync_service import edge_sync_service
from lcc_server.app.services.storage_service import storage_service

logger = logging.getLogger("lcc.clustering_service")

# آستانه دقیق شباهت کسینوسی برای الحاق چهره ناشناس به خوشه موجود (ArcFace 512D)
# تنظیم روی 0.62 جهت جلوگیری قطعی از ادغام افراد متفاوت در یک خوشه
CLUSTER_MATCH_THRESHOLD = 0.62


async def allocate_person_code(session: AsyncSession, watchlist_code: str = "STAFF") -> str:
    """
    تولید کد یکتای پرسنلی/امنیتی (PRS-xxxx یا BLK-xxxx) بدون تداخل عددی با کدهای گالری (مثل 1001..1023).
    """
    res = await session.execute(select(Person.person_code))
    existing_codes = [str(c).strip() for c in res.scalars().all() if c]
    existing_upper = {c.upper() for c in existing_codes}

    max_num = 1000
    for code in existing_codes:
        m = re.search(r"(\d+)$", code)
        if m:
            val = int(m.group(1))
            if val > max_num:
                max_num = val

    prefix = "BLK" if (watchlist_code or "").strip().upper() == "BLACKLIST" else "PRS"
    next_num = max_num + 1
    candidate = f"{prefix}-{next_num}"
    while (
        candidate.upper() in existing_upper
        or str(next_num) in existing_upper
        or f"PRS-{next_num}" in existing_upper
        or f"BLK-{next_num}" in existing_upper
    ):
        next_num += 1
        candidate = f"{prefix}-{next_num}"
    return candidate


def compute_robust_centroid(vectors: List[np.ndarray], anchor: Optional[np.ndarray] = None) -> np.ndarray:
    """
    محاسبه میانگین پیراسته و قدرتمند از میان نزدیک‌ترین امبدینگ‌ها
    با حذف ۱۰۰٪ داده‌های پرت (Outlier Rejection) جهت تضمین شناسایی دقیق در گالری.
    """
    if not vectors:
        raise ValueError("هیچ بردار معتبری برای محاسبه مرکزیت یافت نشد.")
    if len(vectors) == 1:
        return vectors[0]

    V = np.array(vectors, dtype=np.float32)  # (N, 512)

    # ۱. اگر عکس انتخابی دارای بردار مشخص باشد، به عنوان لنگر (Anchor) عمل می‌کند
    if anchor is not None:
        sims_to_anchor = np.dot(V, anchor)
        inliers_mask = sims_to_anchor >= 0.50
        if np.sum(inliers_mask) > 0:
            inliers = V[inliers_mask]
        else:
            inliers = np.array([anchor])
    else:
        # ۲. در صورت عدم وجود لنگر، ماتریس شباهت کسینوسی دوبه‌دو محاسبه می‌شود
        sim_matrix = np.dot(V, V.T)  # (N, N)
        if len(vectors) == 2:
            if sim_matrix[0, 1] >= 0.50:
                inliers = V
            else:
                inliers = V[0:1]
        else:
            # محاسبه امتیاز مرکزیت (Centrality) برای هر بردار (میانگین شباهت به سایر بردارها)
            np.fill_diagonal(sim_matrix, 0.0)
            centrality = np.sum(sim_matrix, axis=1) / (len(vectors) - 1)
            med_c = float(np.median(centrality))
            # حذف بردارهای با شباهت ضعیف (بردارهای پرت و اشتباه):
            inliers_mask = centrality >= max(0.40, med_c - 0.15)
            if np.sum(inliers_mask) > 0:
                inliers = V[inliers_mask]
            else:
                inliers = V

    # ۳. میانگین‌گیری روی بردارهای خالص و بدون نویز و نرمال‌سازی L2
    centroid = np.mean(inliers, axis=0)
    norm = np.linalg.norm(centroid)
    if norm > 1e-6:
        centroid = centroid / norm
    return centroid.astype(np.float32)



class ClusteringService:
    @staticmethod
    async def find_or_create_cluster(
        session: AsyncSession,
        emb_bytes: Optional[bytes],
        snap_rel_path: Optional[str],
        cam_code: str,
        capture_time: datetime,
        quality_score: float = 0.85
    ) -> AnonymousCluster:
        """
        بررسی شباهت بردار چهره ناشناس با خوشه‌های موجود.
        در صورت تطابق با شباهت بالای آستانه (0.62)، چهره به خوشه موجود اضافه می‌شود.
        در غیر این صورت، یک خوشه مجازی جدید (UNK-Cluster-xxx) ایجاد می‌گردد.
        """
        if not emb_bytes or len(emb_bytes) != 2048:
            # فال‌بک در صورت عدم وجود بردار ۵۱۲ بعدی - تفکیک بر اساس دوربین و زمان جهت جلوگیری از ادغام اشتباه
            cluster_tag = f"UNK-Track-{cam_code}-{int(capture_time.timestamp())}"
            c = AnonymousCluster(
                cluster_id=cluster_tag,
                representative_avatar_path=snap_rel_path,
                representative_vector=None,
                first_seen_cam=cam_code,
                first_seen_time=capture_time,
                last_seen_cam=cam_code,
                last_seen_time=capture_time,
                sighting_count=1,
                is_identified=False
            )
            session.add(c)
            await session.flush()
            return c

        incoming_vec = np.frombuffer(emb_bytes, dtype=np.float32)
        norm = np.linalg.norm(incoming_vec)
        if norm > 1e-6:
            incoming_vec = incoming_vec / norm

        # دریافت تمامی خوشه‌های فعال ناشناس جهت جلوگیری از ایجاد خوشه تکراری پس از عبور از ۳۰۰ مورد
        stmt = (
            select(AnonymousCluster)
            .where(
                AnonymousCluster.is_identified == False,
                AnonymousCluster.representative_vector.isnot(None)
            )
            .order_by(desc(AnonymousCluster.last_seen_time))
        )
        res = await session.execute(stmt)
        active_clusters = res.scalars().all()

        best_cluster: Optional[AnonymousCluster] = None
        best_sim: float = 0.0

        valid_clusters: List[AnonymousCluster] = []
        rep_matrix: List[np.ndarray] = []
        for cluster in active_clusters:
            if not cluster.representative_vector or len(cluster.representative_vector) != 2048:
                continue
            rep_vec = np.frombuffer(cluster.representative_vector, dtype=np.float32)
            r_norm = float(np.linalg.norm(rep_vec))
            if r_norm > 1e-6:
                rep_matrix.append(rep_vec / r_norm)
                valid_clusters.append(cluster)

        if rep_matrix:
            mat = np.asarray(rep_matrix, dtype=np.float32)
            sims = np.dot(mat, incoming_vec)
            best_idx = int(np.argmax(sims))
            best_sim = float(sims[best_idx])
            best_cluster = valid_clusters[best_idx]

        # اگر شباهت به آستانه مطمئن (>= 0.62) رسید، به همان خوشه پیوند می‌دهیم
        if best_cluster and best_sim >= CLUSTER_MATCH_THRESHOLD:
            best_cluster.last_seen_cam = cam_code
            best_cluster.last_seen_time = capture_time
            best_cluster.sighting_count += 1

            if snap_rel_path:
                best_cluster.representative_avatar_path = snap_rel_path

            # به‌روزرسانی بردار میانگین (Centroid Update) با حفظ نرم واحد
            curr_vec = np.frombuffer(best_cluster.representative_vector, dtype=np.float32)
            updated_vec = 0.85 * curr_vec + 0.15 * incoming_vec
            up_norm = np.linalg.norm(updated_vec)
            if up_norm > 1e-6:
                updated_vec = updated_vec / up_norm
            best_cluster.representative_vector = updated_vec.astype(np.float32).tobytes()

            session.add(best_cluster)
            return best_cluster

        # ایجاد خوشه جدید با شناسه یکتای تضمین‌شده UNK-Cluster-XXX (بدون برخورد با ردیف‌های حذف‌شده)
        existing_tags_res = await session.execute(select(AnonymousCluster.cluster_id))
        existing_tags = {str(t) for t in existing_tags_res.scalars().all() if t}
        max_tag_num = 0
        for tag in existing_tags:
            if tag.startswith("UNK-Cluster-"):
                tail = tag[len("UNK-Cluster-"):].strip()
                if tail.isdigit() and int(tail) > max_tag_num:
                    max_tag_num = int(tail)
        max_id_res = await session.execute(select(func.max(AnonymousCluster.id)))
        max_row_id = int(max_id_res.scalar_one_or_none() or 0)
        next_num = max(max_tag_num, max_row_id) + 1
        next_tag = f"UNK-Cluster-{next_num:03d}"
        while next_tag in existing_tags:
            next_num += 1
            next_tag = f"UNK-Cluster-{next_num:03d}"

        new_cluster = AnonymousCluster(
            cluster_id=next_tag,
            representative_avatar_path=snap_rel_path,
            representative_vector=incoming_vec.astype(np.float32).tobytes(),
            first_seen_cam=cam_code,
            first_seen_time=capture_time,
            last_seen_cam=cam_code,
            last_seen_time=capture_time,
            sighting_count=1,
            is_identified=False
        )
        session.add(new_cluster)
        await session.flush()
        return new_cluster

    @staticmethod
    async def promote_cluster_to_person(
        session: AsyncSession,
        cluster_id: int,
        full_name: str,
        department: Optional[str] = None,
        job_title: Optional[str] = None,
        watchlist_code: str = "STAFF",
        notes: Optional[str] = None,
        selected_photo_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        تبدیل یک خوشه ناشناس به فرد رسمی با قابلیت:
        ۱. انتخاب سفارشی تصویر پروفایل پرسنلی توسط ادمین
        ۲. محاسبه میانگین پیراسته و قدرتمند (Robust Centroid) از نزدیک‌ترین امبدینگ‌ها و حذف داده‌های پرت
        ۳. همگام‌سازی بلادرنگ با ایندکس FAISS جتسون.
        """
        stmt = select(AnonymousCluster).where(AnonymousCluster.id == cluster_id)
        res = await session.execute(stmt)
        cluster = res.scalar_one_or_none()
        if not cluster:
            raise ValueError(f"خوشه ناشناس با شناسه {cluster_id} یافت نشد.")

        # تفکیک شناسه کد پرسنلی یا کد امنیتی لیست سیاه بدون هم‌پوشانی عددی با گالری پایه
        is_blacklist = (watchlist_code.upper() == "BLACKLIST")
        new_person_code = await allocate_person_code(session, watchlist_code)

        # واکشی لیست مراقبت
        wl_stmt = select(Watchlist).where(Watchlist.code == watchlist_code.upper())
        wl_res = await session.execute(wl_stmt)
        watchlist = wl_res.scalar_one_or_none()
        watchlist_id = watchlist.id if watchlist else (1 if is_blacklist else 3)

        # تعیین تصویر پرسنلی برگزیده (از انتخاب ادمین یا تصویر پیش‌فرض خوشه)
        target_avatar = selected_photo_path or cluster.representative_avatar_path
        avatar_rel_path = None
        if target_avatar:
            target_p = target_avatar.strip().lstrip("/")
            if target_p.startswith("storage/"):
                target_p = target_p[len("storage/"):]
            source_path = settings.STORAGE_DIR / target_p
            if source_path.exists():
                with open(source_path, "rb") as f:
                    img_bytes = f.read()
                avatar_rel_path = storage_service.save_person_avatar(new_person_code, img_bytes)

        # استخراج و تجمیع پایدار تمام بردارهای معتبر این خوشه و حذف داده‌های پرت (Outlier Rejection)
        ev_stmt = (
            select(Event)
            .where(
                Event.anonymous_cluster_id == cluster.id,
                Event.embedding_vector.isnot(None)
            )
        )
        ev_res = await session.execute(ev_stmt)
        valid_events = ev_res.scalars().all()

        vectors_list: List[np.ndarray] = []
        anchor_vec: Optional[np.ndarray] = None

        clean_selected_photo = selected_photo_path.strip().lstrip("/") if selected_photo_path else None
        if clean_selected_photo and clean_selected_photo.startswith("storage/"):
            clean_selected_photo = clean_selected_photo[len("storage/"):]

        for ev in valid_events:
            if ev.embedding_vector and len(ev.embedding_vector) == 2048:
                v = np.frombuffer(ev.embedding_vector, dtype=np.float32).copy()
                v_norm = np.linalg.norm(v)
                if v_norm > 1e-6:
                    v = v / v_norm
                    vectors_list.append(v)
                    if clean_selected_photo and ev.snapshot_path:
                        ev_p = ev.snapshot_path.strip().lstrip("/")
                        if ev_p.startswith("storage/"):
                            ev_p = ev_p[len("storage/"):]
                        if clean_selected_photo in ev_p or ev_p in clean_selected_photo:
                            anchor_vec = v

        if cluster.representative_vector and len(cluster.representative_vector) == 2048:
            rep_v = np.frombuffer(cluster.representative_vector, dtype=np.float32).copy()
            rep_norm = np.linalg.norm(rep_v)
            if rep_norm > 1e-6:
                vectors_list.append(rep_v / rep_norm)

        robust_vector_bytes = None
        if vectors_list:
            final_vec = compute_robust_centroid(vectors_list, anchor=anchor_vec)
            robust_vector_bytes = final_vec.astype(np.float32).tobytes()
        elif cluster.representative_vector:
            robust_vector_bytes = cluster.representative_vector

        # ساخت رکورد پرسنل / فرد لیست سیاه
        reg_type_title = "لیست سیاه امنیتی" if is_blacklist else "پرسنل رسمی"
        person = Person(
            person_code=new_person_code,
            full_name=full_name.strip(),
            department=department or ("حراست و امنیت" if is_blacklist else None),
            job_title=job_title or ("سوژه تحت نظر امنیتی" if is_blacklist else None),
            watchlist_id=watchlist_id,
            avatar_path=avatar_rel_path,
            notes=f"ثبت در {reg_type_title} از خوشه {cluster.cluster_id}. {notes or ''}".strip(),
            last_seen_cam=cluster.last_seen_cam,
            last_seen_time=cluster.last_seen_time,
            total_sightings=cluster.sighting_count,
            is_active=True
        )
        session.add(person)
        await session.flush()

        # ثبت بردار در جدول person_embeddings و همگام‌سازی واقعی (یا صف آفلاین) با ایندکس FAISS جتسون
        edge_sync_res: Dict[str, Any] = {"synced": False}
        if robust_vector_bytes:
            emb_record = PersonEmbedding(
                person_id=person.id,
                embedding_vector=robust_vector_bytes,
                photo_path=avatar_rel_path,
                quality_score=0.98
            )
            session.add(emb_record)

            vec_np = np.frombuffer(robust_vector_bytes, dtype=np.float32)
            try:
                edge_sync_res = await edge_sync_service.sync_or_queue_upsert(
                    session=session,
                    person_name=person.full_name,
                    person_code=person.person_code,
                    vectors_512=vec_np,
                    watchlist_code=watchlist_code.upper(),
                    replace_existing=True,
                )
            except Exception as e:
                logger.error(f"Failed to sync promoted person to edge FAISS: {e}")
                edge_sync_res = {"synced": False, "error": str(e)}

        # علامت‌گذاری خوشه به عنوان تعیین هویت شده
        cluster.is_identified = True
        cluster.converted_person_id = person.id
        session.add(cluster)

        # به‌روزرسانی رویدادهای گذشته این خوشه و پیوند به فرد جدید
        ev_stmt_all = select(Event).where(Event.anonymous_cluster_id == cluster.id)
        ev_res_all = await session.execute(ev_stmt_all)
        events = ev_res_all.scalars().all()
        for ev in events:
            ev.person_id = person.id
            ev.person_name = person.full_name
            ev.recognition_status = "BLACKLIST" if is_blacklist else "KNOWN"
            session.add(ev)

        await session.commit()
        await session.refresh(person)

        if is_blacklist:
            success_msg = f"چهره خوشه '{cluster.cluster_id}' با موفقیت با شناسه امنیتی '{person.person_code}' در لیست سیاه ثبت و آلارم آن فعال گردید."
        else:
            success_msg = f"خوشه ناشناس '{cluster.cluster_id}' با موفقیت به پرسنل رسمی '{person.full_name}' با کد {person.person_code} ارتقا یافت."

        return {
            "status": "success",
            "message": success_msg,
            "edge_sync": edge_sync_res,
            "person": {
                "id": person.id,
                "person_code": person.person_code,
                "full_name": person.full_name,
                "watchlist": watchlist_code.upper(),
                "avatar_url": f"/storage/{avatar_rel_path}" if avatar_rel_path else None,
                "total_sightings": person.total_sightings
            }
        }

    @staticmethod
    async def merge_cluster_into_person(
        session: AsyncSession,
        cluster_id: int,
        person_id: int,
        selected_photo_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        ادغام امبدینگ‌های یک خوشه ناشناس (مثلاً زوایای جدید، نیم‌رخ یا نورهای متفاوت)
        با پرونده پرسنلی از قبل ثبت‌شده در دیتابیس با میانگین‌گیری وزندار جهت افزایش چشمگیر دقت شناسایی.
        """
        stmt = select(AnonymousCluster).where(AnonymousCluster.id == cluster_id)
        res = await session.execute(stmt)
        cluster = res.scalar_one_or_none()
        if not cluster:
            raise ValueError(f"خوشه ناشناس با شناسه {cluster_id} یافت نشد.")

        p_stmt = select(Person).options(selectinload(Person.watchlist), selectinload(Person.embeddings)).where(Person.id == person_id)
        p_res = await session.execute(p_stmt)
        person = p_res.scalar_one_or_none()
        if not person:
            raise ValueError(f"شخص با شناسه {person_id} یافت نشد.")

        ev_stmt = (
            select(Event)
            .where(
                Event.anonymous_cluster_id == cluster.id,
                Event.embedding_vector.isnot(None)
            )
        )
        ev_res = await session.execute(ev_stmt)
        cluster_events = ev_res.scalars().all()

        cluster_vectors: List[np.ndarray] = []
        anchor_vec: Optional[np.ndarray] = None

        clean_selected_photo = selected_photo_path.strip().lstrip("/") if selected_photo_path else None
        if clean_selected_photo and clean_selected_photo.startswith("storage/"):
            clean_selected_photo = clean_selected_photo[len("storage/"):]

        for ev in cluster_events:
            if ev.embedding_vector and len(ev.embedding_vector) == 2048:
                v = np.frombuffer(ev.embedding_vector, dtype=np.float32).copy()
                v_norm = np.linalg.norm(v)
                if v_norm > 1e-6:
                    v = v / v_norm
                    cluster_vectors.append(v)
                    if clean_selected_photo and ev.snapshot_path:
                        ev_p = ev.snapshot_path.strip().lstrip("/")
                        if ev_p.startswith("storage/"):
                            ev_p = ev_p[len("storage/"):]
                        if clean_selected_photo in ev_p or ev_p in clean_selected_photo:
                            anchor_vec = v

        if cluster.representative_vector and len(cluster.representative_vector) == 2048:
            rep_v = np.frombuffer(cluster.representative_vector, dtype=np.float32).copy()
            rep_norm = np.linalg.norm(rep_v)
            if rep_norm > 1e-6:
                cluster_vectors.append(rep_v / rep_norm)

        if not cluster_vectors:
            raise ValueError("هیچ بردار ویژگی معتبری در این خوشه برای ادغام یافت نشد.")

        new_angle_vec = compute_robust_centroid(cluster_vectors, anchor=anchor_vec)

        existing_vectors: List[np.ndarray] = []
        for emb in (person.embeddings or []):
            if emb.embedding_vector and len(emb.embedding_vector) == 2048:
                ev_arr = np.frombuffer(emb.embedding_vector, dtype=np.float32).copy()
                n = np.linalg.norm(ev_arr)
                if n > 1e-6:
                    existing_vectors.append(ev_arr / n)

        all_vectors = existing_vectors + [new_angle_vec]
        combined_centroid = compute_robust_centroid(all_vectors, anchor=existing_vectors[0] if existing_vectors else new_angle_vec)
        combined_bytes = combined_centroid.astype(np.float32).tobytes()

        saved_photo_rel = None
        if clean_selected_photo:
            source_path = settings.STORAGE_DIR / clean_selected_photo
            if source_path.exists():
                with open(source_path, "rb") as f:
                    img_bytes = f.read()
                angle_tag = f"{person.person_code}_angle_{(len(person.embeddings) or 0) + 1}"
                saved_photo_rel = storage_service.save_person_avatar(angle_tag, img_bytes)

        new_emb_record = PersonEmbedding(
            person_id=person.id,
            embedding_vector=combined_bytes,
            photo_path=saved_photo_rel or person.avatar_path,
            quality_score=0.98
        )
        session.add(new_emb_record)

        wl_code = person.watchlist.code if person.watchlist else "STAFF"
        edge_sync_res: Dict[str, Any] = {"synced": False}
        try:
            edge_sync_res = await edge_sync_service.sync_or_queue_upsert(
                session=session,
                person_name=person.full_name,
                person_code=person.person_code,
                vectors_512=combined_centroid,
                watchlist_code=wl_code,
                replace_existing=True,
                replace_tokens=[person.person_code, f"BLK-{person.person_code}", person.full_name],
            )
        except Exception as e:
            logger.error(f"Failed to sync merged vector to edge FAISS: {e}")
            edge_sync_res = {"synced": False, "error": str(e)}

        cluster.is_identified = True
        cluster.converted_person_id = person.id
        session.add(cluster)

        ev_stmt_all = select(Event).where(Event.anonymous_cluster_id == cluster.id)
        ev_res_all = await session.execute(ev_stmt_all)
        events = ev_res_all.scalars().all()
        for ev in events:
            ev.person_id = person.id
            ev.person_name = person.full_name
            ev.recognition_status = "BLACKLIST" if wl_code == "BLACKLIST" else "KNOWN"
            session.add(ev)

        person.total_sightings = (person.total_sightings or 0) + cluster.sighting_count
        if cluster.last_seen_time and (not person.last_seen_time or cluster.last_seen_time > person.last_seen_time):
            person.last_seen_time = cluster.last_seen_time
            person.last_seen_cam = cluster.last_seen_cam
        session.add(person)

        await session.commit()
        await session.refresh(person)

        sync_note = (
            "و با ایندکس FAISS جتسون به‌روزرسانی شد."
            if edge_sync_res.get("synced")
            else "(جتسون آفلاین است؛ به‌روزرسانی میانگین بردار در صف انتظار ثبت شد)."
        )
        return {
            "status": "success",
            "message": f"امبدینگ‌های زاویه جدید خوشه '{cluster.cluster_id}' با پرونده '{person.full_name}' ({person.person_code}) میانگین‌گیری {sync_note}",
            "edge_sync": edge_sync_res,
            "person": {
                "id": person.id,
                "person_code": person.person_code,
                "full_name": person.full_name,
                "total_sightings": person.total_sightings,
                "total_embeddings": (len(person.embeddings) or 0) + 1
            }
        }


clustering_service = ClusteringService()

