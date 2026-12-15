import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
import numpy as np
from sqlalchemy import select, or_, func
from sqlalchemy.orm import selectinload
from lcc_server.app.core.config import settings
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.models.person import Person
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.models.event import Event
from lcc_server.app.services.storage_service import storage_service
from lcc_server.app.services.rule_engine import rule_engine
from lcc_server.app.services.clustering_service import clustering_service
from lcc_server.app.services.edge_sync_service import edge_sync_service
from lcc_server.app.services.fleet_service import fleet_service
from lcc_server.app.services.websocket_manager import ws_manager

logger = logging.getLogger("lcc.tcp_ingest")


class TCPIngestionServer:
    def __init__(self, host: str = settings.TCP_INGEST_HOST, port: int = settings.TCP_INGEST_PORT):
        self.host = host
        self.port = port
        self.server: Optional[asyncio.Server] = None
        self._running = False

    @staticmethod
    def _build_token_variants(tokens: List[str]) -> List[str]:
        """ساخت صورت‌های نرمال‌شده از کد/نام بدون حذف پیشوند امنیتی BLK-."""
        variants: List[str] = []
        for tok in tokens:
            t = (tok or "").strip()
            if not t or t in ("ناشناس", "Unknown", "UNKNOWN"):
                continue
            t_low = t.lower()
            for v in (t, t_low, t_low.replace(" ", "_"), t_low.replace("_", " ")):
                if v and v not in variants:
                    variants.append(v)
        return variants

    @classmethod
    async def _resolve_person_for_detection(
        cls, session, raw_code: str, raw_name: str
    ) -> Optional[Person]:
        """
        تطبیق دقیق فرد بر اساس شناسه یکتا بدون تداخل کدهای گالری پایه (مثل 1001) با پیشوند لیست سیاه (مثل BLK-1001):
          ۱. تطبیق دقیق person_code (با حفظ BLK- در صورت وجود)
          ۲. در صورت نبود تطابق دقیق و داشتن پیشوند BLK-، جستجوی کد بدون پیشوند فقط در افراد لیست سیاه
          ۳. در صورت نبود پیشوند BLK-، جستجوی BLK-<code> فقط در افراد غیر لیست سیاه (در حال بازگردانی)
          ۴. تطبیق پشتیبان با نام کامل
        """
        exact_tokens = cls._build_token_variants([raw_code, raw_name])
        if exact_tokens:
            exact_lowers = [c.lower() for c in exact_tokens]
            exact_spaces = [c.lower().replace("_", " ") for c in exact_tokens]
            p_res = await session.execute(
                select(Person).options(selectinload(Person.watchlist)).where(
                    or_(
                        Person.person_code.in_(exact_tokens),
                        func.lower(Person.person_code).in_(exact_lowers),
                        func.replace(func.lower(Person.person_code), "_", " ").in_(exact_spaces),
                    )
                )
            )
            person = p_res.scalars().first()
            if person:
                return person

        # بررسی تبدیل‌های BLK- فقط با تطابق سطح نظارتی هم‌خوان تا فردی مثل 1001 (VIP) ربوده نشود
        blk_stripped_raw = []
        non_blk_prefixed_raw = []
        for tok in (raw_code, raw_name):
            t = (tok or "").strip()
            if not t or t in ("ناشناس", "Unknown", "UNKNOWN"):
                continue
            if t.lower().startswith("blk-"):
                stripped = t[4:].strip()
                if stripped:
                    blk_stripped_raw.append(stripped)
            else:
                non_blk_prefixed_raw.append(f"BLK-{t}")

        if blk_stripped_raw:
            st_variants = cls._build_token_variants(blk_stripped_raw)
            p_res = await session.execute(
                select(Person)
                .join(Person.watchlist)
                .options(selectinload(Person.watchlist))
                .where(
                    Watchlist.code == "BLACKLIST",
                    or_(
                        Person.person_code.in_(st_variants),
                        func.lower(Person.person_code).in_([c.lower() for c in st_variants]),
                    ),
                )
            )
            person = p_res.scalars().first()
            if person:
                return person

        if non_blk_prefixed_raw:
            pr_variants = cls._build_token_variants(non_blk_prefixed_raw)
            p_res = await session.execute(
                select(Person)
                .join(Person.watchlist)
                .options(selectinload(Person.watchlist))
                .where(
                    Watchlist.code != "BLACKLIST",
                    or_(
                        Person.person_code.in_(pr_variants),
                        func.lower(Person.person_code).in_([c.lower() for c in pr_variants]),
                    ),
                )
            )
            person = p_res.scalars().first()
            if person:
                return person

        clean_raw = (raw_name or "").strip()
        if clean_raw and clean_raw not in ("ناشناس", "Unknown", "UNKNOWN"):
            clean_lower = clean_raw.lower()
            clean_norm_space = clean_lower.replace("_", " ")
            clean_norm_under = clean_lower.replace(" ", "_")
            p_res = await session.execute(
                select(Person).options(selectinload(Person.watchlist)).where(
                    or_(
                        func.lower(Person.full_name) == clean_lower,
                        func.lower(Person.full_name) == clean_norm_space,
                        func.lower(Person.full_name) == clean_norm_under,
                        func.replace(func.lower(Person.full_name), "_", " ") == clean_norm_space,
                    )
                )
            )
            return p_res.scalars().first()
        return None

    async def start(self):
        """Start non-blocking TCP socket server."""
        self._running = True
        self.server = await asyncio.start_server(
            self.handle_client, self.host, self.port,
            limit=32 * 1024 * 1024  # 32 MB buffer for large base64 snapshots
        )
        addrs = ", ".join(str(sock.getsockname()) for sock in self.server.sockets)
        logger.info(f"📡 [TCP Ingestion] Listening on {addrs} (Gateway Socket Ingest)")

    async def stop(self):
        """Stop TCP socket server."""
        self._running = False
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            logger.info("🛑 [TCP Ingestion] Stopped.")

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Handle incoming streaming TCP connection from edge gateway."""
        peer = writer.get_extra_info("peername")
        logger.info(f"🔌 [TCP Client Connected] {peer}")
        connected_devices = set()

        try:
            while self._running:
                line = await reader.readline()
                if not line:
                    break
                
                try:
                    line_str = line.decode("utf-8").strip()
                    if not line_str:
                        continue
                    pkt = json.loads(line_str)
                    dev_id = await self.process_packet(pkt, peer)
                    if dev_id:
                        connected_devices.add(dev_id)
                except json.JSONDecodeError as je:
                    logger.warning(f"⚠️ Invalid JSON from {peer}: {je}")
                except Exception as e:
                    logger.error(f"❌ Error processing packet from {peer}: {e}", exc_info=True)
                    
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning(f"⚠️ Client connection error {peer}: {e}")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            logger.info(f"🔌 [TCP Client Disconnected] {peer}")

            # بروزرسانی آنی وضعیت آفلاین برای دستگاه‌ها و دوربین‌هایی که اتصال سوکت آنها قطع شد
            for dev_id in connected_devices:
                try:
                    async with AsyncSessionLocal() as session:
                        res = await session.execute(
                            select(EdgeDevice).options(selectinload(EdgeDevice.cameras)).where(EdgeDevice.device_id == dev_id)
                        )
                        dev = res.scalar_one_or_none()
                        if dev:
                            dev.status = "OFFLINE"
                            dev.deepstream_fps = 0.0
                            for cam in dev.cameras:
                                cam.status = "OFFLINE"
                                cam.fps = 0.0
                            await session.commit()
                            await ws_manager.broadcast({
                                "type": "telemetry_update",
                                "device_id": dev.device_id,
                                "status": "OFFLINE",
                                "deepstream_fps": 0.0,
                                "gpu_temp": 0.0,
                                "cpu_temp": 0.0
                            })
                except Exception as e:
                    logger.warning(f"Error marking device offline on disconnect: {e}")

    async def process_packet(self, pkt: Dict[str, Any], peer: Any = None):
        """Parse standard gateway payload and store structured records in DB."""
        payload = pkt.get("payload", pkt)
        cam_code = payload.get("camera_source", "cam_0")
        ts_str = payload.get("timestamp")
        pkt_type = str(pkt.get("type", "")).upper()
        device_id = str(pkt.get("source") or payload.get("sender_source", "jetson_edge")).strip()
        peer_ip = peer[0] if (peer and len(peer) > 0) else "127.0.0.1"

        # تفکیک و پردازش بلادرنگ بسته‌های تله‌متری و سلامت دستگاه‌های جتسون
        if pkt_type == "TELEMETRY" or ("cpu_temp" in payload and "detections" not in payload):
            async with AsyncSessionLocal() as session:
                telem_data = payload if ("cpu_temp" in payload or "gpu_temp" in payload) else pkt.get("telemetry", {})
                if "ip_address" not in telem_data and peer_ip not in ("127.0.0.1", "localhost"):
                    telem_data["ip_address"] = peer_ip
                device = await fleet_service.update_device_telemetry(session, device_id, telem_data)
                
                # همگام‌سازی بلادرنگ دوربین‌های معرفی‌شده و رزولوشن فعال این نود
                dev_fw = int(payload.get("frame_width") or 0)
                dev_fh = int(payload.get("frame_height") or 0)
                dev_fps = float(payload.get("fps") or 30.0)
                dev_res = str(payload.get("resolution") or "").strip()
                if not dev_res and dev_fw > 0 and dev_fh > 0:
                    dev_res = f"{dev_fw}x{dev_fh} @ {int(round(dev_fps))}fps"

                cams_list = payload.get("cameras", [])
                synced_cams_ws = []
                if device and cams_list:
                    now_utc = datetime.now(timezone.utc)
                    for cam_info in cams_list:
                        c_code = cam_info.get("camera_code")
                        if not c_code:
                            continue
                        c_fw = int(cam_info.get("frame_width") or dev_fw or 0)
                        c_fh = int(cam_info.get("frame_height") or dev_fh or 0)
                        c_fps = float(cam_info.get("fps") or dev_fps or 30.0)
                        c_res = str(cam_info.get("resolution") or "").strip()
                        if c_res and "@" not in c_res:
                            c_res = f"{c_res} @ {int(round(c_fps))}fps"
                        elif not c_res and c_fw > 0 and c_fh > 0:
                            c_res = f"{c_fw}x{c_fh} @ {int(round(c_fps))}fps"
                        elif not c_res:
                            c_res = dev_res

                        c_res_result = await session.execute(select(Camera).where(Camera.camera_code == c_code))
                        cam_obj = c_res_result.scalar_one_or_none()
                        if not cam_obj:
                            cam_obj = Camera(
                                camera_code=c_code,
                                name=cam_info.get("name", f"دوربین {c_code}"),
                                location=cam_info.get("location", f"موقعیت {c_code}"),
                                stream_url=cam_info.get("stream_url", f"http://127.0.0.1:8080/stream?cam={c_code}"),
                                status="ONLINE",
                                is_active=True,
                                fps=c_fps,
                                resolution=c_res or "1920x1080 @ 30fps",
                                edge_device_id=device.id,
                                last_heartbeat=now_utc
                            )
                            session.add(cam_obj)
                        else:
                            cam_obj.status = "ONLINE"
                            cam_obj.is_active = True
                            cam_obj.fps = c_fps
                            if c_res:
                                cam_obj.resolution = c_res
                            cam_obj.edge_device_id = device.id
                            cam_obj.last_heartbeat = now_utc
                            if "name" in cam_info:
                                cam_obj.name = cam_info["name"]
                            if "location" in cam_info:
                                cam_obj.location = cam_info["location"]
                            if "stream_url" in cam_info and cam_info["stream_url"]:
                                cam_obj.stream_url = cam_info["stream_url"]
                            session.add(cam_obj)
                        synced_cams_ws.append({
                            "camera_code": c_code,
                            "resolution": cam_obj.resolution,
                            "fps": cam_obj.fps,
                            "status": cam_obj.status,
                        })
                    await session.commit()
                    if synced_cams_ws:
                        await ws_manager.broadcast({
                            "type": "cameras_sync",
                            "device_id": device_id,
                            "resolution": dev_res or synced_cams_ws[0]["resolution"],
                            "cameras": synced_cams_ws,
                        })
                try:
                    if await edge_sync_service.count_pending_sync(session) > 0:
                        await edge_sync_service.flush_pending_sync(session)
                        await session.commit()
                except Exception as exc:
                    logger.warning(f"Failed auto-flushing pending edge sync on telemetry: {exc}")
            return device_id

        # Parse timestamp
        capture_time = datetime.now(timezone.utc)
        if ts_str:
            try:
                # Handle ISO format
                capture_time = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if capture_time.tzinfo is None:
                    capture_time = capture_time.replace(tzinfo=timezone.utc)
            except Exception:
                pass

        detections = payload.get("detections", [])
        if not detections:
            # Fallback for single detection format
            if "person_name" in payload:
                detections = [payload]

        img_b64 = payload.get("image_base64") or payload.get("image_b64")
        full_snap_rel_path = None
        crop_rel_paths = []

        async with AsyncSessionLocal() as session:
            try:
                # ۰. تفکیک هوشمند و خودکار دستگاه جتسون فرستنده بر اساس شناسه منبع پکت
                dev_res = await session.execute(
                    select(EdgeDevice).where(EdgeDevice.device_id == device_id)
                )
                edge_dev = dev_res.scalar_one_or_none()
                if not edge_dev:
                    edge_dev = EdgeDevice(
                        device_id=device_id,
                        name=f"انویدیا جتسون ({device_id})",
                        model_type="NVIDIA Jetson Orin NX (16GB)",
                        ip_address=peer_ip,
                        status="ONLINE",
                        last_heartbeat=capture_time
                    )
                    session.add(edge_dev)
                    await session.flush()
                else:
                    edge_dev.status = "ONLINE"
                    edge_dev.last_heartbeat = capture_time
                    if peer_ip not in ("127.0.0.1", "localhost") and edge_dev.ip_address in ("127.0.0.1", "192.168.1.120"):
                        edge_dev.ip_address = peer_ip
                    session.add(edge_dev)

                primary_dev_id = edge_dev.id

                # ۱. همگام‌سازی دوربین به نود جتسون صاحب آن + رزولوشن واقعی استریم
                res = await session.execute(
                    select(Camera).where(Camera.camera_code == cam_code)
                )
                camera = res.scalar_one_or_none()
                expected_stream_url = f"http://127.0.0.1:8080/stream?cam={cam_code}"
                pkt_fw = int(payload.get("frame_width") or 0)
                pkt_fh = int(payload.get("frame_height") or 0)
                pkt_res = str(payload.get("resolution") or "").strip()
                if pkt_res and "@" not in pkt_res:
                    pkt_res = f"{pkt_res} @ 30fps"
                elif not pkt_res and pkt_fw > 0 and pkt_fh > 0:
                    pkt_res = f"{pkt_fw}x{pkt_fh} @ 30fps"

                if not camera:
                    camera = Camera(
                        camera_code=cam_code,
                        name=f"دوربین {cam_code}",
                        location=f"ورودی {cam_code}",
                        stream_url=expected_stream_url,
                        is_active=True,
                        status="ONLINE",
                        fps=30.0,
                        resolution=pkt_res or "1920x1080 @ 30fps",
                        edge_device_id=primary_dev_id,
                        last_heartbeat=capture_time
                    )
                    session.add(camera)
                    await session.flush()
                else:
                    camera.status = "ONLINE"
                    camera.is_active = True
                    camera.fps = float(camera.fps or 30.0)
                    if pkt_res and not (camera.resolution or "").startswith(f"{pkt_fw}x{pkt_fh}" if pkt_fw > 0 and pkt_fh > 0 else pkt_res.split("@")[0].strip()):
                        camera.resolution = pkt_res
                    camera.last_heartbeat = capture_time
                    if not camera.stream_url or camera.stream_url.startswith("rtsp://"):
                        camera.stream_url = expected_stream_url
                    camera.edge_device_id = primary_dev_id
                    session.add(camera)

                # اگر در پکت تردد، اطلاعات تله‌متری دستگاه وجود دارد، بروزرسانی شود
                if "telemetry" in pkt or "telemetry" in payload:
                    t_data = pkt.get("telemetry") or payload.get("telemetry")
                    if isinstance(t_data, dict):
                        await fleet_service.update_device_telemetry(session, device_id, t_data)

                # ۲. شناسایی هویت، لیست مراقبت و وضعیت امنیتی پیش از ترسیم کادر روی تصویر فول‌فریم
                resolved_items = []
                annotated_detections = []
                for det in detections:
                    raw_name = str(det.get("person_name", "ناشناس")).strip()
                    raw_code = str(det.get("person_code", "")).strip()
                    status_str = str(det.get("recognition_status", "UNKNOWN")).upper()
                    conf = float(det.get("confidence", 0.0))
                    quality = float(det.get("quality_score", 0.0))
                    spoof = float(det.get("spoof_score", 0.0))
                    track_id = int(det.get("track_id", 0))
                    dwell = float(det.get("dwell_seconds", 0.0))
                    box_list = det.get("box", [])
                    bbox_str = ",".join(str(int(b)) for b in box_list) if box_list else None

                    emb_bytes = None
                    raw_emb = det.get("embedding")
                    if raw_emb:
                        try:
                            if isinstance(raw_emb, list):
                                emb_bytes = np.array(raw_emb, dtype=np.float32).tobytes()
                            elif isinstance(raw_emb, bytes):
                                emb_bytes = raw_emb
                        except Exception:
                            pass

                    identity_key = raw_code or raw_name
                    is_unknown = (
                        status_str == "UNKNOWN"
                        or (not raw_code and raw_name in ("ناشناس", "Unknown", "UNKNOWN", ""))
                    )
                    blk_hint = (
                        status_str == "BLACKLIST"
                        or raw_code.upper().startswith("BLK-")
                        or raw_name.upper().startswith("BLK-")
                    )

                    person = None
                    person_id = None
                    person_full_name = "ناشناس"
                    wl_code = "UNKNOWN"
                    wl_color = "#f59e0b"
                    p_avatar = None
                    rec_status = "UNKNOWN" if is_unknown else status_str

                    if not is_unknown:
                        person = await self._resolve_person_for_detection(session, raw_code, raw_name)
                        if not person:
                            person_id = None
                            person_full_name = identity_key
                            if blk_hint:
                                rec_status = "BLACKLIST"
                                wl_code = "BLACKLIST"
                                wl_color = "#ef4444"
                            else:
                                wl_code = "KNOWN"
                                wl_color = "#10b981"
                        else:
                            person.last_seen_cam = cam_code
                            person.last_seen_time = capture_time
                            person.last_seen_confidence = conf
                            person.total_sightings = (person.total_sightings or 0) + 1
                            session.add(person)
                            await session.flush()

                            person_id = person.id
                            person_full_name = person.full_name
                            p_avatar = f"/storage/{person.avatar_path}" if person.avatar_path else None
                            if person.watchlist:
                                wl_code = person.watchlist.code
                                wl_color = person.watchlist.color_hex or ("#ef4444" if wl_code == "BLACKLIST" else "#10b981")
                            elif person.person_code and person.person_code.upper().startswith("BLK-"):
                                wl_code = "BLACKLIST"
                                wl_color = "#ef4444"
                            else:
                                wl_code = "STAFF"
                                wl_color = "#10b981"

                            if wl_code == "BLACKLIST" or (person.person_code and person.person_code.upper().startswith("BLK-")):
                                rec_status = "BLACKLIST"

                    resolved_items.append({
                        "det": det,
                        "conf": conf,
                        "quality": quality,
                        "spoof": spoof,
                        "track_id": track_id,
                        "dwell": dwell,
                        "box_list": box_list,
                        "bbox_str": bbox_str,
                        "emb_bytes": emb_bytes,
                        "is_unknown": is_unknown,
                        "person": person,
                        "person_id": person_id,
                        "person_full_name": person_full_name,
                        "rec_status": rec_status,
                        "wl_code": wl_code,
                        "wl_color": wl_color,
                        "p_avatar": p_avatar,
                    })

                    ann_det = dict(det)
                    ann_det["recognition_status"] = rec_status
                    ann_det["watchlist_code"] = wl_code
                    ann_det["person_name"] = (raw_code or raw_name or person_full_name) if rec_status == "BLACKLIST" else person_full_name
                    annotated_detections.append(ann_det)

                # ۳. ذخیره فریم خام تمیز، برش کراپ خام چهره‌ها و فریم با کادر برای سازگاری با خروجی‌ها
                frame_w = pkt_fw
                frame_h = pkt_fh
                if img_b64:
                    try:
                        raw_bytes = base64.b64decode(img_b64)
                        saved_res = storage_service.save_annotated_frame_and_crops(
                            image_bytes=raw_bytes,
                            detections=annotated_detections,
                            capture_time=capture_time
                        )
                        full_snap_rel_path = saved_res.get("full_path")
                        raw_snap_rel_path = saved_res.get("raw_path")
                        crop_rel_paths = saved_res.get("crops", [])
                        frame_w = int(saved_res.get("frame_width") or frame_w or 0)
                        frame_h = int(saved_res.get("frame_height") or frame_h or 0)
                    except Exception as e:
                        logger.warning(f"Failed to annotate/save snapshot: {e}")
                        raw_snap_rel_path = storage_service.save_base64_snapshot(img_b64, capture_time)
                        full_snap_rel_path = raw_snap_rel_path
                else:
                    raw_snap_rel_path = None

                camera_res_changed = False
                if frame_w > 0 and frame_h > 0:
                    dim_prefix = f"{frame_w}x{frame_h}"
                    if not (camera.resolution or "").startswith(dim_prefix):
                        camera.resolution = f"{dim_prefix} @ {int(round(camera.fps or 30.0))}fps"
                        session.add(camera)
                        camera_res_changed = True

                events_ws_batch = []
                alarms_ws_batch = []

                for idx, item in enumerate(resolved_items):
                    det = item["det"]
                    face_crop_rel = crop_rel_paths[idx] if idx < len(crop_rel_paths) else None
                    snap_rel_path = raw_snap_rel_path or full_snap_rel_path or face_crop_rel
                    anon_id = None

                    if item["is_unknown"]:
                        cluster = await clustering_service.find_or_create_cluster(
                            session=session,
                            emb_bytes=item["emb_bytes"],
                            snap_rel_path=face_crop_rel or snap_rel_path,
                            cam_code=cam_code,
                            capture_time=capture_time,
                            quality_score=item["quality"]
                        )
                        anon_id = cluster.id

                    det_meta = dict(det) if isinstance(det, dict) else {}
                    if face_crop_rel:
                        det_meta["_crop_path"] = face_crop_rel
                    if raw_snap_rel_path:
                        det_meta["_raw_path"] = raw_snap_rel_path
                    if full_snap_rel_path:
                        det_meta["_full_path"] = full_snap_rel_path
                    if frame_w > 0 and frame_h > 0:
                        det_meta["_frame_w"] = frame_w
                        det_meta["_frame_h"] = frame_h

                    event = Event(
                        timestamp=capture_time,
                        camera_id=camera.id,
                        camera_code=cam_code,
                        recognition_status=item["rec_status"],
                        person_id=item["person_id"],
                        person_name=item["person_full_name"],
                        anonymous_cluster_id=anon_id,
                        confidence=item["conf"],
                        quality_score=item["quality"],
                        spoof_score=item["spoof"],
                        track_id=item["track_id"],
                        bbox=item["bbox_str"],
                        snapshot_path=snap_rel_path,
                        embedding_vector=item["emb_bytes"],
                        dwell_seconds=item["dwell"],
                        raw_metadata=json.dumps(det_meta, ensure_ascii=False)
                    )
                    session.add(event)
                    await session.flush()

                    alarms = await rule_engine.evaluate_event(session, event)
                    await session.flush()

                    crop_url = f"/storage/{face_crop_rel}" if face_crop_rel else None
                    raw_url = f"/storage/{raw_snap_rel_path}" if raw_snap_rel_path else None
                    snap_url = f"/storage/{snap_rel_path}" if snap_rel_path else None
                    events_ws_batch.append({
                        "id": event.id,
                        "timestamp": capture_time.strftime("%H:%M:%S"),
                        "timestamp_iso": capture_time.isoformat(),
                        "camera_code": cam_code,
                        "camera_name": camera.name,
                        "recognition_status": event.recognition_status,
                        "person_id": item["person_id"],
                        "person_name": event.person_name,
                        "person_avatar": item["p_avatar"],
                        "crop_url": crop_url,
                        "raw_snapshot_url": raw_url or snap_url,
                        "watchlist_code": item["wl_code"],
                        "watchlist_color": item["wl_color"],
                        "confidence": int(round(item["conf"] * 100)),
                        "quality_score": int(round(item["quality"] * 100)),
                        "spoof_score": round(item["spoof"], 2),
                        "dwell_seconds": item["dwell"],
                        "snapshot_url": raw_url or snap_url,
                        "full_snapshot_url": f"/storage/{full_snap_rel_path}" if full_snap_rel_path else raw_url,
                        "track_id": item["track_id"],
                        "bbox": item["box_list"],
                        "frame_width": frame_w or None,
                        "frame_height": frame_h or None,
                        "camera_resolution": camera.resolution,
                    })

                    for a in alarms:
                        alarms_ws_batch.append({
                            "id": a.id,
                            "event_id": event.id,
                            "severity": a.severity,
                            "status": a.status,
                            "message": a.message,
                            "rule_type": getattr(a, "_rule_type", None) or (
                                "BLACKLIST" if ("لیست سیاه" in a.message or "بحرانی" in a.message)
                                else ("RESTRICTED_ZONE" if "زون غیرمجاز" in a.message
                                else ("SPOOF" if "جعل هویت" in a.message
                                else "CUSTOM"))
                            ),
                            "camera_code": cam_code,
                            "camera_name": camera.name,
                            "person_name": event.person_name,
                            "snapshot_url": f"/storage/{snap_rel_path}" if snap_rel_path else None,
                            "full_snapshot_url": f"/storage/{full_snap_rel_path}" if full_snap_rel_path else None,
                            "created_at": capture_time.strftime("%H:%M:%S")
                        })

                await session.commit()
                logger.info(f"✅ [TCP Ingestion] Recorded {len(detections)} detection(s) from {cam_code}")

                for ev_ws in events_ws_batch:
                    await ws_manager.broadcast_event(ev_ws)
                for a_data in alarms_ws_batch:
                    await ws_manager.broadcast_alarm(a_data)
                if camera_res_changed:
                    await ws_manager.broadcast({
                        "type": "cameras_sync",
                        "device_id": device_id,
                        "cameras": [{
                            "camera_code": camera.camera_code,
                            "resolution": camera.resolution,
                            "fps": camera.fps,
                            "status": camera.status,
                        }],
                    })

                return device_id
            except Exception as e:
                await session.rollback()
                logger.error(f"❌ Database error saving event: {e}", exc_info=True)
                return device_id


tcp_ingestion = TCPIngestionServer()

