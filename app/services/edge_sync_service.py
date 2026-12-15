"""
edge_sync_service.py - سرویس همگام‌سازی واقعی، اتمیک و مقاوم با برد جتسون (آنلاین / صف آفلاین)
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, List, Sequence

import faiss
import httpx
import numpy as np
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.models.pending_sync import PendingEdgeSync

logger = logging.getLogger("lcc.edge_sync")

_DEFAULT_JETSON_DIR = Path(__file__).resolve().parent.parent.parent.parent
JETSON_DIR = Path(os.getenv("JETSON_PIPELINE_DIR", str(_DEFAULT_JETSON_DIR)))


class EdgeSyncService:
    def __init__(self):
        self.config_path = JETSON_DIR / "face_tracking" / "config.json"
        self.index_path = JETSON_DIR / "face_tracking" / "face_index.bin"
        self.meta_path = JETSON_DIR / "face_tracking" / "face_meta.json"
        self.root_index_path = JETSON_DIR / "face_index.bin"
        self.root_meta_path = JETSON_DIR / "face_meta.json"
        self.gateway_url = os.getenv("JETSON_GATEWAY_URL", "http://127.0.0.1:5000").rstrip("/")
        self._flush_lock = asyncio.Lock()
        self._load_paths()

    def _is_remote_mode(self) -> bool:
        if os.getenv("LCC_REMOTE_EDGE_SYNC", "").lower() in ("1", "true", "yes"):
            return True
        return not (self.index_path.parent.is_dir() and self.index_path.exists())

    @staticmethod
    def canonical_identity_token(
        person_code: Optional[str],
        person_name: str,
        watchlist_code: str = "STAFF",
    ) -> str:
        """محاسبه توکن یکتای استاندارد در متادیتای جتسون"""
        token = (person_code or "").strip() or (person_name or "").strip()
        if watchlist_code and watchlist_code.upper() == "BLACKLIST" and not token.upper().startswith("BLK-"):
            token = f"BLK-{token}"
        return token

    @staticmethod
    def _normalize_vectors(vectors: Any) -> List[List[float]]:
        """تبدیل ورودی تکی یا لیستی بردارهای ۵۱۲ بعدی به لیست بردارهای نرمال‌شده"""
        if vectors is None:
            return []
        if isinstance(vectors, np.ndarray) and vectors.ndim == 1:
            items = [vectors]
        elif isinstance(vectors, (list, tuple)) and vectors and isinstance(vectors[0], (int, float)):
            items = [vectors]
        else:
            items = list(vectors)

        out: List[List[float]] = []
        for item in items:
            arr = np.asarray(item, dtype=np.float32).reshape(-1)
            if arr.size != 512:
                continue
            norm = float(np.linalg.norm(arr))
            if not np.isfinite(norm) or norm < 1e-6:
                continue
            out.append((arr / norm).astype(np.float32).tolist())
        return out

    @staticmethod
    def _atomic_write_json(path: Path, data: Any):
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(str(tmp), str(path))
        os.utime(str(path), None)

    @staticmethod
    def _atomic_write_faiss(path: Path, index: Any):
        tmp = path.with_suffix(path.suffix + ".tmp")
        faiss.write_index(index, str(tmp))
        os.replace(str(tmp), str(path))
        os.utime(str(path), None)

    def _load_paths(self):
        env_gw = os.getenv("JETSON_GATEWAY_URL", "").strip()
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                gal = cfg.get("gallery", {})
                idx_name = gal.get("index_file", "face_index.bin")
                meta_name = gal.get("meta_file", "face_meta.json")

                ft_idx = JETSON_DIR / "face_tracking" / idx_name
                ft_meta = JETSON_DIR / "face_tracking" / meta_name
                if ft_idx.exists():
                    self.index_path = ft_idx
                    self.meta_path = ft_meta
                else:
                    self.index_path = JETSON_DIR / idx_name
                    self.meta_path = JETSON_DIR / meta_name

                gw = cfg.get("gateway", {})
                port = gw.get("web_preview_port", 5000)
                if not env_gw:
                    self.gateway_url = f"http://127.0.0.1:{port}"
            except Exception as e:
                logger.warning(f"Error loading edge paths from config: {e}")

    async def check_edge_status(self, session: Optional[AsyncSession] = None) -> Dict[str, Any]:
        """بررسی واقعی آنلاین/آفلاین بودن نود جتسون بر پایه ضربان قلب دیتابیس و گیت‌وی HTTP"""
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=20)
        devices: List[EdgeDevice] = []
        online_devices: List[EdgeDevice] = []

        if session is not None:
            dev_res = await session.execute(select(EdgeDevice).order_by(EdgeDevice.id.desc()))
            devices = dev_res.scalars().all()
            for d in devices:
                if (d.status or "").upper() == "OFFLINE":
                    continue
                hb = d.last_heartbeat
                if hb:
                    if hb.tzinfo is None:
                        hb = hb.replace(tzinfo=timezone.utc)
                    if hb >= cutoff:
                        online_devices.append(d)

        active_dev = online_devices[0] if online_devices else (devices[0] if devices else None)
        heartbeat_online = len(online_devices) > 0

        gateway_url = self.gateway_url
        if (
            active_dev
            and active_dev.ip_address
            and not active_dev.ip_address.startswith("127.")
            and not os.getenv("JETSON_GATEWAY_URL", "").strip()
        ):
            gateway_url = f"http://{active_dev.ip_address}:5000"

        gateway_reachable = False
        gateway_status: Dict[str, Any] = {}
        try:
            async with httpx.AsyncClient(timeout=0.7) as client:
                resp = await client.get(f"{gateway_url.rstrip('/')}/status")
                if resp.status_code == 200:
                    gateway_reachable = True
                    try:
                        gateway_status = resp.json()
                    except Exception:
                        gateway_status = {}
        except Exception:
            gateway_reachable = False

        edge_connected = heartbeat_online or gateway_reachable
        dev_name = (active_dev.name or active_dev.device_id) if active_dev else "Jetson Edge"
        dev_ip = (active_dev.ip_address if active_dev else None) or "127.0.0.1"
        is_local_host = dev_ip in ("127.0.0.1", "localhost", "::1")

        return {
            "edge_connected": edge_connected,
            "heartbeat_online": heartbeat_online,
            "gateway_reachable": gateway_reachable,
            "gateway_url": gateway_url,
            "gateway_status": gateway_status,
            "online_devices_count": len(online_devices),
            "edge_device_id": active_dev.device_id if active_dev else "jetson_edge",
            "edge_device_name": dev_name,
            "edge_device_ip": dev_ip,
            "edge_is_local": is_local_host,
            "deepstream_fps": round(float(active_dev.deepstream_fps or 0.0), 1) if (active_dev and heartbeat_online) else 0.0,
            "gpu_temp": round(float(active_dev.gpu_temp or 0.0), 1) if (active_dev and heartbeat_online) else 0.0,
        }

    async def fetch_edge_gallery_info(self, edge_status: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """دریافت وضعیت زنده گالری FAISS از جتسون (فهرست توکن‌ها و تعداد بردارها)"""
        st = edge_status or await self.check_edge_status()
        if st.get("gateway_reachable"):
            gw_url = st["gateway_url"].rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.get(f"{gw_url}/api/gallery/info")
                    if resp.status_code == 200:
                        return resp.json()
            except Exception as e:
                logger.warning(f"Failed fetching /api/gallery/info from {gw_url}: {e}")

        # Fallback only if co-located AND Edge node is verified online via heartbeat
        if st.get("edge_connected") and not self._is_remote_mode() and self.meta_path.is_file() and self.index_path.is_file():
            try:
                with open(self.meta_path, "r", encoding="utf-8") as mf:
                    raw_meta = json.load(mf)
                unique_tokens = list(dict.fromkeys(str(m).strip() for m in raw_meta if str(m).strip()))
                idx = faiss.read_index(str(self.index_path))
                return {
                    "total_embeddings": idx.ntotal,
                    "unique_tokens_count": len(unique_tokens),
                    "tokens": unique_tokens,
                    "source": "local_fs_online",
                }
            except Exception:
                pass
        return None

    async def _post_gateway_async(self, gateway_url: str, endpoint: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.post(f"{gateway_url.rstrip('/')}{endpoint}", json=payload)
                if resp.status_code == 200:
                    return resp.json()
                logger.warning(f"[EdgeSync] Gateway HTTP {resp.status_code} on {endpoint}: {resp.text}")
        except Exception as e:
            logger.debug(f"[EdgeSync] HTTP {endpoint} unavailable: {e}")
        return None

    def _local_upsert_vectors(
        self,
        identity_token: str,
        vectors_list: List[List[float]],
        replace_existing: bool = True,
        replace_tokens: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """به‌روزرسانی اتمیک FAISS محلی (فقط وقتی نود آنلاین و هم‌مکان باشد)"""
        if not vectors_list:
            return {"synced": False, "reason": "No valid 512-D vectors"}

        replace_set = {str(t).strip() for t in (replace_tokens or [identity_token]) if t and str(t).strip()}
        replace_set.add(identity_token)

        meta: List[str] = []
        if self.meta_path.exists():
            try:
                with open(self.meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                meta = []

        old_idx = faiss.read_index(str(self.index_path)) if self.index_path.exists() else faiss.IndexFlatIP(512)
        ntotal = old_idx.ntotal
        keep_idx = (
            [i for i, m in enumerate(meta) if str(m).strip() not in replace_set and i < ntotal]
            if replace_existing else list(range(min(len(meta), ntotal)))
        )
        replaced_count = max(0, ntotal - len(keep_idx)) if replace_existing else 0

        new_idx = faiss.IndexFlatIP(512)
        new_meta = [meta[i] for i in keep_idx]
        if keep_idx:
            kept_vecs = np.asarray([old_idx.reconstruct(i) for i in keep_idx], dtype=np.float32)
            new_idx.add(kept_vecs)

        add_mat = np.asarray(vectors_list, dtype=np.float32)
        new_idx.add(add_mat)
        new_meta.extend([identity_token] * len(vectors_list))

        for p in [self.index_path, self.root_index_path]:
            if p.parent.is_dir():
                self._atomic_write_faiss(p, new_idx)
        for mp in [self.meta_path, self.root_meta_path]:
            if mp.parent.is_dir():
                self._atomic_write_json(mp, new_meta)

        return {
            "synced": True,
            "mode": "local_fs",
            "token": identity_token,
            "replaced": replaced_count,
            "added": len(vectors_list),
            "total_embeddings": new_idx.ntotal,
        }

    def _local_remove_tokens(self, tokens: Sequence[str]) -> Dict[str, Any]:
        remove_set = {str(k).strip() for k in tokens if k and str(k).strip()}
        if not remove_set or not self.meta_path.exists() or not self.index_path.exists():
            return {"removed": False, "removed_embeddings": 0}

        with open(self.meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        index = faiss.read_index(str(self.index_path))
        ntotal = index.ntotal
        keep_indices = [i for i, name in enumerate(meta) if str(name).strip() not in remove_set and i < ntotal]
        removed_count = ntotal - len(keep_indices)
        if removed_count <= 0:
            return {"removed": False, "removed_embeddings": 0, "remaining": ntotal}

        new_index = faiss.IndexFlatIP(512)
        new_meta = [meta[i] for i in keep_indices]
        if keep_indices:
            vecs = np.asarray([index.reconstruct(i) for i in keep_indices], dtype=np.float32)
            new_index.add(vecs)

        for p in [self.index_path, self.root_index_path]:
            if p.parent.is_dir():
                self._atomic_write_faiss(p, new_index)
        for mp in [self.meta_path, self.root_meta_path]:
            if mp.parent.is_dir():
                self._atomic_write_json(mp, new_meta)

        return {"removed": True, "removed_embeddings": removed_count, "remaining": new_index.ntotal}

    def _local_rename_tokens(self, old_tokens: Sequence[str], new_token: str) -> Dict[str, Any]:
        clean_old = {str(t).strip() for t in old_tokens if t and str(t).strip()}
        clean_new = str(new_token or "").strip()
        if not clean_old or not clean_new or clean_old == {clean_new}:
            return {"renamed": False, "replaced": 0}

        replaced = 0
        updated_files = 0
        for mp in [self.meta_path, self.root_meta_path]:
            if not mp.exists():
                continue
            with open(mp, "r", encoding="utf-8") as f:
                meta = json.load(f)
            changed = False
            for i, tok in enumerate(meta):
                if str(tok).strip() in clean_old:
                    meta[i] = clean_new
                    changed = True
                    replaced += 1
            if changed:
                self._atomic_write_json(mp, meta)
                updated_files += 1
        return {"renamed": updated_files > 0, "replaced": replaced}

    async def _enqueue_op(
        self,
        session: AsyncSession,
        op_type: str,
        identity_token: str,
        person_code: Optional[str],
        payload: Dict[str, Any],
        reason: str = "Edge device offline",
    ) -> PendingEdgeSync:
        """ثبت عملیات در صف ماندگار pending_edge_sync با حذف عملیات‌های تکراری قبلی همان توکن"""
        existing_res = await session.execute(
            select(PendingEdgeSync).where(
                PendingEdgeSync.status == "PENDING",
                PendingEdgeSync.identity_token == identity_token,
            )
        )
        now = datetime.now(timezone.utc)
        for old_row in existing_res.scalars().all():
            old_row.status = "DONE"
            old_row.last_error = f"Superseded by {op_type}"
            old_row.synced_at = now
            session.add(old_row)

        entry = PendingEdgeSync(
            op_type=op_type,
            identity_token=identity_token,
            person_code=person_code,
            payload_json=json.dumps(payload, ensure_ascii=False),
            status="PENDING",
            attempts=0,
            last_error=reason,
        )
        session.add(entry)
        await session.flush()
        logger.info(f"⏳ [EdgeSync Queue] Enqueued {op_type} for token '{identity_token}' ({reason})")
        return entry

    async def count_pending_sync(self, session: AsyncSession) -> int:
        cnt = await session.scalar(
            select(func.count(PendingEdgeSync.id)).where(PendingEdgeSync.status == "PENDING")
        )
        return int(cnt or 0)

    async def _dispatch_single_op(
        self,
        op_type: str,
        payload: Dict[str, Any],
        edge_status: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """اجرای واقعی یک عملیات روی نود جتسون آنلاین (ترجیحاً از طریق HTTP Gateway)"""
        if not edge_status.get("edge_connected"):
            return None

        gw_url = edge_status["gateway_url"]
        if edge_status.get("gateway_reachable"):
            if op_type == "UPSERT_PERSON":
                return await self._post_gateway_async(gw_url, "/api/gallery/upsert", payload)
            if op_type == "REMOVE_PERSON":
                return await self._post_gateway_async(gw_url, "/api/gallery/remove", payload)
            if op_type == "RENAME_TOKEN":
                return await self._post_gateway_async(gw_url, "/api/gallery/rename", payload)
            return None

        # Co-located node alive via TCP heartbeat even if gateway preview server is disabled
        if not self._is_remote_mode():
            if op_type == "UPSERT_PERSON":
                return self._local_upsert_vectors(
                    identity_token=payload["identity_token"],
                    vectors_list=payload.get("vectors_512", []),
                    replace_existing=bool(payload.get("replace_existing", True)),
                    replace_tokens=payload.get("replace_tokens"),
                )
            if op_type == "REMOVE_PERSON":
                return self._local_remove_tokens(payload.get("tokens", []))
            if op_type == "RENAME_TOKEN":
                return self._local_rename_tokens(payload.get("old_tokens", []), payload.get("new_token", ""))
        return None

    async def sync_or_queue_upsert(
        self,
        session: AsyncSession,
        person_name: str,
        person_code: str,
        vectors_512: Any,
        watchlist_code: str = "STAFF",
        replace_existing: bool = True,
        replace_tokens: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """ارسال آنی یا صف‌بندی به‌روزرسانی اتمیک بردار چهره در جتسون"""
        vecs_norm = self._normalize_vectors(vectors_512)
        if not vecs_norm:
            return {"synced": False, "queued": False, "reason": "No valid 512-D embeddings"}

        token = self.canonical_identity_token(person_code, person_name, watchlist_code)
        rep_toks = list(dict.fromkeys([t for t in (replace_tokens or []) if t] + [token, person_code]))
        payload = {
            "person_name": person_name,
            "person_code": person_code,
            "identity_token": token,
            "watchlist": watchlist_code,
            "vectors_512": vecs_norm,
            "replace_existing": replace_existing,
            "replace_tokens": rep_toks,
        }

        st = await self.check_edge_status(session)
        if st["edge_connected"]:
            res = await self._dispatch_single_op("UPSERT_PERSON", payload, st)
            if res is not None:
                return {
                    "synced": True,
                    "queued": False,
                    "edge_connected": True,
                    "mode": "gateway_http" if st["gateway_reachable"] else "local_fs_online",
                    "person_name": person_name,
                    "person_code": person_code,
                    "token": token,
                    "total_embeddings": int(res.get("total_embeddings", 0)),
                    "replaced": int(res.get("replaced", 0)),
                    "added": int(res.get("added", len(vecs_norm))),
                }

        await self._enqueue_op(
            session=session,
            op_type="UPSERT_PERSON",
            identity_token=token,
            person_code=person_code,
            payload=payload,
            reason="نود جتسون آفلاین است؛ در انتظار اتصال برای همگام‌سازی",
        )
        return {
            "synced": False,
            "queued": True,
            "edge_connected": False,
            "mode": "offline_queued",
            "person_name": person_name,
            "person_code": person_code,
            "token": token,
            "pending_count": await self.count_pending_sync(session),
        }

    async def sync_or_queue_remove(
        self,
        session: AsyncSession,
        tokens: Sequence[str],
        person_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_tokens = [str(t).strip() for t in tokens if t and str(t).strip()]
        if not clean_tokens:
            return {"synced": False, "queued": False, "reason": "No tokens specified"}

        primary_tok = clean_tokens[0]
        payload = {"tokens": clean_tokens}

        st = await self.check_edge_status(session)
        if st["edge_connected"]:
            res = await self._dispatch_single_op("REMOVE_PERSON", payload, st)
            if res is not None:
                return {
                    "synced": True,
                    "queued": False,
                    "edge_connected": True,
                    "removed": bool(res.get("removed", True)),
                    "removed_embeddings": int(res.get("removed_embeddings", 0)),
                }

        await self._enqueue_op(
            session=session,
            op_type="REMOVE_PERSON",
            identity_token=primary_tok,
            person_code=person_code or primary_tok,
            payload=payload,
            reason="نود جتسون آفلاین است؛ حذف پس از اتصال اعمال می‌شود",
        )
        return {
            "synced": False,
            "queued": True,
            "edge_connected": False,
            "removed": False,
            "pending_count": await self.count_pending_sync(session),
        }

    async def sync_or_queue_rename(
        self,
        session: AsyncSession,
        old_tokens: Sequence[str],
        new_token: str,
        person_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_old = [str(t).strip() for t in old_tokens if t and str(t).strip()]
        clean_new = str(new_token or "").strip()
        if not clean_old or not clean_new:
            return {"renamed": False, "synced": False}

        payload = {"old_tokens": clean_old, "new_token": clean_new}
        st = await self.check_edge_status(session)
        if st["edge_connected"]:
            res = await self._dispatch_single_op("RENAME_TOKEN", payload, st)
            if res is not None:
                return {
                    "synced": True,
                    "queued": False,
                    "edge_connected": True,
                    "renamed": bool(res.get("renamed", True)),
                    "replaced": int(res.get("replaced", 0)),
                }

        await self._enqueue_op(
            session=session,
            op_type="RENAME_TOKEN",
            identity_token=clean_new,
            person_code=person_code or clean_new,
            payload=payload,
            reason="نود جتسون آفلاین است؛ تغییر شناسه در صف انتظار قرار گرفت",
        )
        return {
            "synced": False,
            "queued": True,
            "edge_connected": False,
            "renamed": False,
            "pending_count": await self.count_pending_sync(session),
        }

    async def flush_pending_sync(
        self,
        session: AsyncSession,
        edge_status: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """تخلیه خودکار صف عملیات‌های معوق بلافاصله پس از آنلاین شدن نود جتسون"""
        async with self._flush_lock:
            st = edge_status or await self.check_edge_status(session)
            pending_res = await session.execute(
                select(PendingEdgeSync)
                .where(PendingEdgeSync.status == "PENDING")
                .order_by(PendingEdgeSync.id.asc())
            )
            rows = pending_res.scalars().all()
            if not rows:
                return {"flushed": 0, "remaining": 0, "edge_connected": st["edge_connected"]}

            if not st["edge_connected"]:
                return {"flushed": 0, "remaining": len(rows), "edge_connected": False}

            flushed = 0
            now = datetime.now(timezone.utc)
            for row in rows:
                try:
                    payload = json.loads(row.payload_json)
                    res = await self._dispatch_single_op(row.op_type, payload, st)
                    if res is not None:
                        row.status = "DONE"
                        row.synced_at = now
                        row.attempts += 1
                        row.last_error = None
                        flushed += 1
                        session.add(row)
                    else:
                        row.attempts += 1
                        row.last_error = "Gateway unreachable during flush"
                        session.add(row)
                        break
                except Exception as exc:
                    row.attempts += 1
                    row.last_error = str(exc)
                    session.add(row)
                    break

            await session.flush()
            remaining = await self.count_pending_sync(session)
            if flushed > 0:
                logger.info(f"✅ [EdgeSync Flush] Flushed {flushed} queued op(s) to Jetson FAISS (remaining={remaining}).")
            return {"flushed": flushed, "remaining": remaining, "edge_connected": True}


edge_sync_service = EdgeSyncService()
