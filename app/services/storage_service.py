import base64
import io
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from PIL import Image, ImageDraw

from lcc_server.app.core.config import settings


class StorageService:
    @staticmethod
    def save_snapshot(image_bytes: bytes, capture_time: Optional[datetime] = None) -> str:
        """Save snapshot image into hierarchical date structure: snaps/YYYY/MM/DD/{uuid}.jpg"""
        if capture_time is None:
            capture_time = datetime.now(timezone.utc)
            
        sub_dir = settings.SNAPS_DIR / capture_time.strftime("%Y/%m/%d")
        sub_dir.mkdir(parents=True, exist_ok=True)
        
        file_name = f"{uuid.uuid4().hex}.jpg"
        file_path = sub_dir / file_name
        
        with open(file_path, "wb") as f:
            f.write(image_bytes)
            
        return f"snaps/{capture_time.strftime('%Y/%m/%d')}/{file_name}"

    @classmethod
    def save_base64_snapshot(cls, image_b64: str, capture_time: Optional[datetime] = None) -> Optional[str]:
        """Decode base64 string and save as snapshot."""
        if not image_b64:
            return None
        try:
            image_bytes = base64.b64decode(image_b64)
            return cls.save_snapshot(image_bytes, capture_time)
        except Exception:
            return None

    @classmethod
    def save_annotated_frame_and_crops(
        cls,
        image_bytes: bytes,
        detections: List[Dict[str, Any]],
        capture_time: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        Draw bounding boxes and status tags on the full frame, create cropped face avatars,
        and save both to persistent disk storage.
        """
        if capture_time is None:
            capture_time = datetime.now(timezone.utc)

        sub_dir = settings.SNAPS_DIR / capture_time.strftime("%Y/%m/%d")
        sub_dir.mkdir(parents=True, exist_ok=True)

        try:
            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        except Exception:
            # Fallback if image data is corrupt
            return {"full_path": cls.save_snapshot(image_bytes, capture_time), "crops": []}

        w_img, h_img = img.size
        # Make a copy for full-frame annotation
        annotated_img = img.copy()
        draw = ImageDraw.Draw(annotated_img)

        crops_paths = []
        u_base = uuid.uuid4().hex

        for idx, det in enumerate(detections):
            box = det.get("box", [])
            if not box or len(box) < 4:
                crops_paths.append(None)
                continue

            ref_w = det.get("_frame_w") or det.get("frame_width")
            ref_h = det.get("_frame_h") or det.get("frame_height")
            x1, y1, x2, y2 = cls._compute_face_rect(w_img, h_img, box, ref_w=ref_w, ref_h=ref_h)

            # HUD Color Coding
            status = str(det.get("recognition_status", "UNKNOWN")).upper()
            spoof = float(det.get("spoof_score", 0.0))
            wl = str(det.get("watchlist_code", "UNKNOWN")).upper()

            if spoof >= 0.5 or status == "SPOOF":
                color = (239, 68, 68)      # Alert Red
            elif wl == "BLACKLIST":
                color = (239, 68, 68)      # Blacklist Red
            elif wl == "VIP":
                color = (168, 85, 247)     # VIP Purple
            elif status == "KNOWN" or wl in ("WHITELIST", "STAFF"):
                color = (16, 185, 129)     # Authorized Emerald Green
            else:
                color = (245, 158, 11)     # Unknown Amber Yellow

            # Draw outer rectangle
            draw.rectangle([x1, y1, x2, y2], outline=color, width=2)

            # High-tech HUD corner brackets
            c_len = max(6, min(20, int((x2 - x1) * 0.2)))
            draw.line([(x1, y1), (x1 + c_len, y1)], fill=color, width=4)
            draw.line([(x1, y1), (x1, y1 + c_len)], fill=color, width=4)
            draw.line([(x2, y1), (x2 - c_len, y1)], fill=color, width=4)
            draw.line([(x2, y1), (x2, y1 + c_len)], fill=color, width=4)
            draw.line([(x1, y2), (x1 + c_len, y2)], fill=color, width=4)
            draw.line([(x1, y2), (x1, y2 - c_len)], fill=color, width=4)
            draw.line([(x2, y2), (x2 - c_len, y2)], fill=color, width=4)
            draw.line([(x2, y2), (x2, y2 - c_len)], fill=color, width=4)

            # Label badge above or below face box
            name = str(det.get("person_name", "ناشناس")).strip()
            conf = int(float(det.get("confidence", 0.0)) * 100)
            if wl == "BLACKLIST" or status == "BLACKLIST":
                badge_text = f"BLACKLIST {conf}%" if conf > 0 else "BLACKLIST"
            elif status == "KNOWN":
                badge_text = f"{name} {conf}%"
            else:
                badge_text = name
            badge_w = min(220, max(80, len(badge_text) * 8 + 14))
            badge_y1 = max(0, y1 - 20)
            draw.rectangle([x1, badge_y1, x1 + badge_w, y1], fill=color)
            draw.text((x1 + 4, badge_y1 + 2), badge_text, fill=(255, 255, 255))

            # Crop face with 25% margin from pure unannotated image (img) for live card thumbnails
            cx1, cy1, cx2, cy2 = cls._expand_with_margin(w_img, h_img, x1, y1, x2, y2, margin_ratio=0.25)

            crop_img = img.crop((cx1, cy1, cx2, cy2))
            crop_file_name = f"{u_base}_crop_{idx}.jpg"
            crop_file_path = sub_dir / crop_file_name
            crop_img.save(crop_file_path, format="JPEG", quality=92)
            crops_paths.append(f"snaps/{capture_time.strftime('%Y/%m/%d')}/{crop_file_name}")

        # Save clean unannotated full frame for UI spotlight overlays and box-free cropping
        raw_file_name = f"{u_base}_raw.jpg"
        raw_file_path = sub_dir / raw_file_name
        img.save(raw_file_path, format="JPEG", quality=90)
        raw_rel_path = f"snaps/{capture_time.strftime('%Y/%m/%d')}/{raw_file_name}"

        # Save annotated full frame (for audit/Excel compatibility)
        full_file_name = f"{u_base}_full.jpg"
        full_file_path = sub_dir / full_file_name
        annotated_img.save(full_file_path, format="JPEG", quality=88)
        full_rel_path = f"snaps/{capture_time.strftime('%Y/%m/%d')}/{full_file_name}"

        return {
            "full_path": full_rel_path,
            "raw_path": raw_rel_path,
            "crops": crops_paths,
            "frame_width": w_img,
            "frame_height": h_img,
        }

    @staticmethod
    def extract_frame_size(raw_metadata: Optional[str]) -> Tuple[int, int]:
        """Extract stored [frame_width, frame_height] from Event.raw_metadata when available."""
        if not raw_metadata:
            return 0, 0
        try:
            meta = json.loads(raw_metadata)
            if isinstance(meta, dict):
                fw = int(meta.get("_frame_w") or meta.get("frame_width") or 0)
                fh = int(meta.get("_frame_h") or meta.get("frame_height") or 0)
                if fw > 0 and fh > 0:
                    return fw, fh
        except Exception:
            pass
        return 0, 0

    @staticmethod
    def _compute_face_rect(
        w_img: int,
        h_img: int,
        box: List[Any],
        ref_w: Optional[float] = None,
        ref_h: Optional[float] = None,
    ) -> Tuple[int, int, int, int]:
        """Convert [left, top, width, height] from normalized or frame coordinates to pixel rect."""
        b0, b1, b2, b3 = float(box[0]), float(box[1]), float(box[2]), float(box[3])

        if b0 <= 1.0 and b1 <= 1.0 and b2 <= 1.0 and b3 <= 1.0 and (b2 > 0 or b3 > 0):
            x1 = int(b0 * w_img)
            y1 = int(b1 * h_img)
            x2 = int((b0 + b2) * w_img)
            y2 = int((b1 + b3) * h_img)
        else:
            try:
                rw = float(ref_w) if ref_w else 0.0
                rh = float(ref_h) if ref_h else 0.0
            except (TypeError, ValueError):
                rw = rh = 0.0
            # By default, bboxes arrive in the exact native pixel space of the attached snapshot (w_img x h_img).
            # Only rescale if caller explicitly declares a different reference frame size (rw x rh).
            scale_x = (w_img / rw) if (w_img > 0 and rw > 0) else 1.0
            scale_y = (h_img / rh) if (h_img > 0 and rh > 0) else 1.0
            x1 = int(b0 * scale_x)
            y1 = int(b1 * scale_y)
            x2 = int((b0 + b2) * scale_x)
            y2 = int((b1 + b3) * scale_y)

        x1 = max(0, min(max(0, w_img - 1), x1))
        y1 = max(0, min(max(0, h_img - 1), y1))
        x2 = max(x1 + 10, min(w_img, x2))
        y2 = max(y1 + 10, min(h_img, y2))
        return x1, y1, x2, y2

    @staticmethod
    def _expand_with_margin(
        w_img: int, h_img: int, x1: int, y1: int, x2: int, y2: int, margin_ratio: float = 0.25
    ) -> Tuple[int, int, int, int]:
        """Expand a pixel face rectangle by margin_ratio within image bounds."""
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)
        margin_x = int(bw * margin_ratio)
        margin_y = int(bh * margin_ratio)
        return (
            max(0, x1 - margin_x),
            max(0, y1 - margin_y),
            min(w_img, x2 + margin_x),
            min(h_img, y2 + margin_y),
        )

    @staticmethod
    def parse_bbox_list(bbox_str: Optional[str], raw_metadata: Optional[str] = None) -> List[float]:
        """Parse [x, y, w, h] coordinates from Event.bbox JSON/CSV or raw_metadata['box']."""
        if bbox_str:
            raw = bbox_str.strip()
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, (list, tuple)) and len(parsed) >= 4:
                    return [round(float(v), 2) for v in parsed[:4]]
            except Exception:
                parts = [p.strip() for p in raw.strip("[]()").split(",") if p.strip()]
                if len(parts) >= 4:
                    try:
                        return [round(float(v), 2) for v in parts[:4]]
                    except Exception:
                        pass

        if raw_metadata:
            try:
                meta = json.loads(raw_metadata)
                if isinstance(meta, dict):
                    box = meta.get("box")
                    if isinstance(box, (list, tuple)) and len(box) >= 4:
                        return [round(float(v), 2) for v in box[:4]]
            except Exception:
                pass
        return []

    @staticmethod
    def _resolve_safe_storage_file(rel_path: Optional[str]) -> Optional[Path]:
        """Resolve a relative storage path inside STORAGE_DIR safely."""
        if not rel_path:
            return None
        clean = str(rel_path).lstrip("/").removeprefix("storage/")
        try:
            storage_root = settings.STORAGE_DIR.resolve()
            candidate = (storage_root / clean).resolve()
            candidate.relative_to(storage_root)
        except Exception:
            return None
        return candidate if candidate.is_file() else None

    @classmethod
    def resolve_crop_rel_path(
        cls,
        snapshot_path: Optional[str],
        raw_metadata: Optional[str] = None,
    ) -> Optional[str]:
        """Find pre-cut face crop file relative to STORAGE_DIR when unambiguously available."""
        if raw_metadata:
            try:
                meta = json.loads(raw_metadata)
                if isinstance(meta, dict):
                    crop_rel = meta.get("_crop_path")
                    if crop_rel and cls._resolve_safe_storage_file(crop_rel):
                        return str(crop_rel).lstrip("/").removeprefix("storage/")
            except Exception:
                pass

        if snapshot_path:
            clean_snap = str(snapshot_path).lstrip("/").removeprefix("storage/")
            if "_crop_" in clean_snap and cls._resolve_safe_storage_file(clean_snap):
                return clean_snap
            base = None
            if clean_snap.endswith("_full.jpg"):
                base = clean_snap[:-9]
            elif clean_snap.endswith("_raw.jpg"):
                base = clean_snap[:-8]
            if base:
                crop0 = f"{base}_crop_0.jpg"
                crop1 = f"{base}_crop_1.jpg"
                if cls._resolve_safe_storage_file(crop0) and not cls._resolve_safe_storage_file(crop1):
                    return crop0
        return None

    @classmethod
    def resolve_raw_snapshot_rel_path(
        cls,
        snapshot_path: Optional[str],
        raw_metadata: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve clean unannotated full frame (_raw.jpg) relative path when present on disk."""
        if raw_metadata:
            try:
                meta = json.loads(raw_metadata)
                if isinstance(meta, dict):
                    raw_rel = meta.get("_raw_path")
                    if raw_rel and cls._resolve_safe_storage_file(raw_rel):
                        return str(raw_rel).lstrip("/").removeprefix("storage/")
            except Exception:
                pass

        if snapshot_path:
            clean_snap = str(snapshot_path).lstrip("/").removeprefix("storage/")
            if clean_snap.endswith("_full.jpg"):
                cand = clean_snap[:-9] + "_raw.jpg"
                if cls._resolve_safe_storage_file(cand):
                    return cand
            if cls._resolve_safe_storage_file(clean_snap):
                return clean_snap
        return None

    @classmethod
    def resolve_event_raw_url(
        cls,
        snapshot_path: Optional[str],
        raw_metadata: Optional[str] = None,
    ) -> Optional[str]:
        """Return /storage URL preferring the unannotated full frame (_raw.jpg) when available."""
        rel = cls.resolve_raw_snapshot_rel_path(snapshot_path, raw_metadata)
        return f"/storage/{rel}" if rel else (f"/storage/{snapshot_path.lstrip('/').removeprefix('storage/')}" if snapshot_path else None)

    @classmethod
    def resolve_event_crop_url(
        cls,
        event_id: int,
        snapshot_path: Optional[str],
        raw_metadata: Optional[str] = None,
        bbox_list: Optional[List[float]] = None,
        cluster_avatar_path: Optional[str] = None,
    ) -> Optional[str]:
        """
        Resolve URL for an event's face crop:
        1) Pre-cut _crop_X.jpg stored in raw_metadata or unambiguous single-face _crop_0.jpg
        2) On-demand crop endpoint /api/v1/events/{id}/face-crop when full/raw snapshot + bbox exist
        3) Cluster representative avatar fallback
        """
        crop_rel = cls.resolve_crop_rel_path(snapshot_path, raw_metadata)
        if crop_rel:
            return f"/storage/{crop_rel}"

        raw_or_snap = cls.resolve_raw_snapshot_rel_path(snapshot_path, raw_metadata) or snapshot_path
        if raw_or_snap and bbox_list and len(bbox_list) >= 4:
            if cls._resolve_safe_storage_file(raw_or_snap):
                return f"/api/v1/events/{event_id}/face-crop"

        if cluster_avatar_path and cls._resolve_safe_storage_file(cluster_avatar_path):
            clean_cluster = str(cluster_avatar_path).lstrip("/").removeprefix("storage/")
            return f"/storage/{clean_cluster}"

        return None

    @classmethod
    def extract_face_crop_bytes(
        cls,
        snapshot_path: Optional[str],
        bbox_str: Optional[str] = None,
        raw_metadata: Optional[str] = None,
        cluster_avatar_path: Optional[str] = None,
    ) -> Optional[bytes]:
        """Return JPEG bytes for an event's cropped face (pre-cut file or live crop from unannotated raw frame)."""
        crop_rel = cls.resolve_crop_rel_path(snapshot_path, raw_metadata)
        if crop_rel:
            crop_file = cls._resolve_safe_storage_file(crop_rel)
            if crop_file:
                return crop_file.read_bytes()

        raw_or_snap = cls.resolve_raw_snapshot_rel_path(snapshot_path, raw_metadata) or snapshot_path
        snap_file = cls._resolve_safe_storage_file(raw_or_snap)
        bbox_list = cls.parse_bbox_list(bbox_str, raw_metadata)
        if snap_file and len(bbox_list) >= 4:
            ref_w, ref_h = cls.extract_frame_size(raw_metadata)
            with Image.open(snap_file) as im:
                rgb = im.convert("RGB")
                w_img, h_img = rgb.size
                x1, y1, x2, y2 = cls._compute_face_rect(
                    w_img,
                    h_img,
                    bbox_list,
                    ref_w=ref_w or None,
                    ref_h=ref_h or None,
                )
                cx1, cy1, cx2, cy2 = cls._expand_with_margin(w_img, h_img, x1, y1, x2, y2, margin_ratio=0.25)
                buf = io.BytesIO()
                rgb.crop((cx1, cy1, cx2, cy2)).save(buf, format="JPEG", quality=90)
                return buf.getvalue()

        cluster_file = cls._resolve_safe_storage_file(cluster_avatar_path)
        if cluster_file:
            return cluster_file.read_bytes()
        return None

    @staticmethod
    def save_person_avatar(person_code: str, image_bytes: bytes) -> str:
        """Save reference profile avatar for a registered person."""
        person_dir = settings.GALLERY_DIR / person_code
        person_dir.mkdir(parents=True, exist_ok=True)
        
        file_path = person_dir / "profile.jpg"
        with open(file_path, "wb") as f:
            f.write(image_bytes)
            
        return f"gallery/{person_code}/profile.jpg"


storage_service = StorageService()

