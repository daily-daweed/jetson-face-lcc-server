"""
embedding_service.py - سرویس استخراج بردار ویژگی چهره منطبق صددرصد بر پایپ‌لاین جتسون و گالری
این ماژول مدل‌های فعال را به‌صورت پویا از هسته جتسون (config.json / face_model.info / config_pgie.txt
یا در حالت سرور مجزا از طریق API جتسون و متغیرهای محیطی) همگام‌سازی می‌کند و بدون تراز ۵ نقطه‌ای
هیچ برداری وارد ایندکس نمی‌کند.
"""

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Tuple, Dict, Any

import cv2
import httpx
import numpy as np

# واردسازی کلاس‌های هسته گالری (در استقرار مجزا می‌توان build_gallery_v4_optimized.py را کنار lcc_server یا در JETSON_PIPELINE_DIR قرار داد)
_DEFAULT_JETSON_DIR = Path(__file__).resolve().parent.parent.parent.parent
_APP_BASE_DIR = Path(__file__).resolve().parent.parent.parent
JETSON_DIR = Path(os.getenv("JETSON_PIPELINE_DIR", str(_DEFAULT_JETSON_DIR)))
FACE_TRACKING_DIR = JETSON_DIR / "face_tracking"
for _cand_dir in (_APP_BASE_DIR, FACE_TRACKING_DIR, JETSON_DIR / "lcc_server", JETSON_DIR):
    if _cand_dir.is_dir() and str(_cand_dir) not in sys.path:
        sys.path.insert(0, str(_cand_dir))

logger = logging.getLogger("lcc.embedding_service")

try:
    from build_gallery_v4_optimized import (
        FastRetinaFace,
        FastArcFace,
        align_face_pipeline,
        FACE_SIZE,
    )
    HAS_GALLERY_UTILS = True
except ImportError:
    FastRetinaFace = None
    FastArcFace = None
    align_face_pipeline = None
    FACE_SIZE = 112
    HAS_GALLERY_UTILS = False
    logger.warning(
        "build_gallery_v4_optimized.py not found; server-side face enrollment "
        "will stay disabled until provided from jetson-deepstream-face-pipeline."
    )

DEFAULT_RETINAFACE_MODEL = "retinaface_r34.onnx"
DEFAULT_ARCFACE_MODEL = "r18_glint360k.onnx"


class EmbeddingService:
    def __init__(self):
        self.config_path = FACE_TRACKING_DIR / "config.json"
        self.model_info_path = FACE_TRACKING_DIR / "face_model.info"
        self.pgie_config_path = FACE_TRACKING_DIR / "config_pgie.txt"

        self.retinaface_model_path: Optional[str] = None
        self.arcface_model_path: Optional[str] = None
        self.active_specs: Dict[str, Any] = {}

        self.detector: Optional[FastRetinaFace] = None
        self.recognizer: Optional[FastArcFace] = None
        self._watched_mtimes: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._last_reload_check = 0.0
        self._reload_lock = threading.Lock()
        self._load_config_and_models()

    def _current_mtimes(self) -> Tuple[float, float, float]:
        return (
            self.config_path.stat().st_mtime if self.config_path.is_file() else 0.0,
            self.model_info_path.stat().st_mtime if self.model_info_path.is_file() else 0.0,
            self.pgie_config_path.stat().st_mtime if self.pgie_config_path.is_file() else 0.0,
        )

    @staticmethod
    def _parse_model_info(path: Path) -> Dict[str, str]:
        info: Dict[str, str] = {}
        if not path.is_file():
            return info
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        info[k.strip()] = v.strip()
        except Exception as e:
            logger.warning(f"Error reading {path}: {e}")
        return info

    @staticmethod
    def _parse_pgie_onnx(path: Path) -> Optional[str]:
        if not path.is_file():
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("onnx-file="):
                        return s.split("=", 1)[1].strip()
        except Exception:
            pass
        return None

    def _resolve_onnx_path(self, raw_spec: Optional[str], kind: str) -> Optional[str]:
        """حل مسیر فایل ONNX در هر دو حالت سرور مجزا و نصب هم‌مکان با جتسون."""
        if not raw_spec:
            return None
        spec = raw_spec.strip()
        if spec.endswith(".engine"):
            spec = spec[:-7] + ".onnx"
        clean_rel = spec.lstrip("./")
        name_only = Path(clean_rel).name
        sub = "detection" if kind == "detection" else "recognition"

        candidates = [
            Path(spec) if Path(spec).is_absolute() else None,
            _APP_BASE_DIR / clean_rel,
            _APP_BASE_DIR / "models" / sub / name_only,
            _APP_BASE_DIR / "models" / name_only,
            JETSON_DIR / clean_rel,
            FACE_TRACKING_DIR / clean_rel,
            JETSON_DIR / "models" / sub / name_only,
            FACE_TRACKING_DIR / "models" / sub / name_only,
            JETSON_DIR / "lcc_server" / "models" / sub / name_only,
        ]
        for c in candidates:
            if c is not None and c.is_file():
                return str(c.resolve())
        return None

    @staticmethod
    def _fetch_remote_edge_models() -> Dict[str, Any]:
        """در حالت استقرار مجزای سرور و جتسون، مدل فعال را از API جتسون استعلام می‌کند."""
        gw_url = os.getenv("JETSON_GATEWAY_URL", "").strip()
        if not gw_url or os.getenv("LCC_REMOTE_EDGE_SYNC", "").lower() not in ("1", "true", "yes"):
            return {}
        try:
            with httpx.Client(timeout=1.5) as client:
                r = client.get(f"{gw_url.rstrip('/')}/api/gallery/info")
                if r.status_code == 200:
                    return r.json()
        except Exception:
            pass
        return {}

    def _collect_model_specs(self) -> Tuple[str, str, Dict[str, Any]]:
        cfg_det = cfg_rec = cfg_built = cfg_pipe_engine = None
        if self.config_path.is_file():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                gal_cfg = cfg.get("gallery", {})
                pipe_cfg = cfg.get("pipeline", {})
                cfg_det = gal_cfg.get("retinaface_model")
                cfg_rec = gal_cfg.get("arcface_model")
                cfg_built = gal_cfg.get("built_with_model")
                cfg_pipe_engine = pipe_cfg.get("arcface_engine")
            except Exception as e:
                logger.warning(f"Error reading config.json: {e}")

        info = self._parse_model_info(self.model_info_path)
        info_rec = info.get("arcface_model_path") or info.get("arcface_model")
        info_det = info.get("retinaface_model_path") or info.get("retinaface_model")
        pgie_det = self._parse_pgie_onnx(self.pgie_config_path)
        remote_info = self._fetch_remote_edge_models()

        env_det = os.getenv("LCC_DETECTION_MODEL", "").strip() or None
        env_rec = os.getenv("LCC_RECOGNITION_MODEL", "").strip() or None

        # اولویت هماهنگی: Env Override -> face_model.info (سازنده ایندکس فعال) / pipeline engine -> gallery config -> PGIE -> remote -> پیش‌فرض فعال
        rec_candidates = [
            env_rec,
            info_rec,
            cfg_pipe_engine,
            cfg_rec,
            cfg_built,
            remote_info.get("built_with_model") or remote_info.get("arcface_model"),
            DEFAULT_ARCFACE_MODEL,
        ]
        det_candidates = [
            env_det,
            info_det,
            pgie_det,
            cfg_det,
            remote_info.get("retinaface_model"),
            DEFAULT_RETINAFACE_MODEL,
        ]

        det_path = next((p for spec in det_candidates if (p := self._resolve_onnx_path(spec, "detection"))), None)
        rec_path = next((p for spec in rec_candidates if (p := self._resolve_onnx_path(spec, "recognition"))), None)

        if not det_path:
            det_path = str(JETSON_DIR / "models" / "detection" / DEFAULT_RETINAFACE_MODEL)
        if not rec_path:
            rec_path = str(JETSON_DIR / "models" / "recognition" / DEFAULT_ARCFACE_MODEL)

        # بررسی هشدار ناهماهنگی بین موتور اجرایی جتسون و سازنده گالری
        rec_name = Path(rec_path).name
        det_name = Path(det_path).name
        rec_stem = Path(rec_path).stem
        pipe_stem = Path(cfg_pipe_engine).stem if cfg_pipe_engine else None
        built_stem = Path(info.get("arcface_model", "") or cfg_built or "").stem
        remote_rec = remote_info.get("built_with_model") or remote_info.get("arcface_model")
        remote_stem = Path(remote_rec).stem if remote_rec else None

        mismatch_reasons = []
        if pipe_stem and built_stem and pipe_stem != built_stem:
            mismatch_reasons.append(f"pipeline={pipe_stem} != gallery={built_stem}")
        if pipe_stem and rec_stem != pipe_stem:
            mismatch_reasons.append(f"server={rec_stem} != pipeline={pipe_stem}")
        if built_stem and rec_stem != built_stem:
            mismatch_reasons.append(f"server={rec_stem} != gallery={built_stem}")
        if remote_stem and rec_stem != remote_stem:
            mismatch_reasons.append(f"server={rec_stem} != jetson={remote_stem}")

        parity_ok = len(mismatch_reasons) == 0
        if not parity_ok:
            logger.warning(f"⚠️ Model mismatch detected: {'; '.join(mismatch_reasons)}")

        specs = {
            "detection_model": det_name,
            "detection_path": det_path,
            "recognition_model": rec_name,
            "recognition_path": rec_path,
            "embedding_dim": 512,
            "models_loaded": bool(self.detector is not None and self.recognizer is not None),
            "config_gallery_arcface": cfg_rec,
            "config_gallery_retinaface": cfg_det,
            "config_pipeline_engine": cfg_pipe_engine,
            "pgie_detection_onnx": pgie_det,
            "faiss_built_with_model": info.get("arcface_model") or cfg_built,
            "remote_edge_models": remote_info if remote_info else None,
            "parity_ok": parity_ok,
            "mismatch_reasons": mismatch_reasons,
            "alignment_mode": "retinaface_5pt_umeyama_112",
        }
        return det_path, rec_path, specs

    def _load_config_and_models(self):
        """بارگذاری مدل‌های مطابق با هسته جتسون و گالری"""
        det_path, rec_path, specs = self._collect_model_specs()
        self.retinaface_model_path = det_path
        self.arcface_model_path = rec_path
        self.active_specs = specs
        self._watched_mtimes = self._current_mtimes()
        self._last_reload_check = time.time()

        if not HAS_GALLERY_UTILS or FastRetinaFace is None or FastArcFace is None:
            return

        logger.info("🧠 [EmbeddingService] Initializing models with exact Jetson core & gallery parity:")
        logger.info(f"   Detection:   {self.retinaface_model_path}")
        logger.info(f"   Recognition: {self.arcface_model_path}")

        try:
            self.detector = FastRetinaFace(self.retinaface_model_path)
            self.recognizer = FastArcFace(self.arcface_model_path)
            logger.info("✅ [EmbeddingService] ONNX models loaded successfully.")
        except Exception as e:
            logger.error(f"❌ [EmbeddingService] Failed to load ONNX models: {e}")

    def _maybe_reload_models(self):
        """بررسی دوره‌ای تغییرات config.json یا face_model.info جهت همگام‌سازی بدون نیاز به ری‌استارت"""
        if not HAS_GALLERY_UTILS or FastRetinaFace is None or FastArcFace is None:
            return
        now = time.time()
        if now - self._last_reload_check < 5.0 and self.detector is not None and self.recognizer is not None:
            return
        with self._reload_lock:
            now = time.time()
            if now - self._last_reload_check < 5.0 and self.detector is not None and self.recognizer is not None:
                return
            self._last_reload_check = now
            cur_mtimes = self._current_mtimes()
            if self.detector is None or self.recognizer is None or cur_mtimes != self._watched_mtimes:
                det_path, rec_path, specs = self._collect_model_specs()
                self._watched_mtimes = cur_mtimes
                self.active_specs = specs
                if self.detector is None or det_path != self.retinaface_model_path:
                    self.detector = FastRetinaFace(det_path)
                    self.retinaface_model_path = det_path
                    logger.info(f"🔄 [EmbeddingService] Detection model synchronized -> {det_path}")
                if self.recognizer is None or rec_path != self.arcface_model_path:
                    self.recognizer = FastArcFace(rec_path)
                    self.arcface_model_path = rec_path
                    logger.info(f"🔄 [EmbeddingService] Recognition model synchronized -> {rec_path}")

    def get_status(self) -> Dict[str, Any]:
        self._maybe_reload_models()
        out = dict(self.active_specs)
        out["models_loaded"] = bool(self.detector is not None and self.recognizer is not None)
        return out

    def switch_model(self, model_name_or_path: str):
        """تغییر دستی مدل شناسایی همگام با جتسون"""
        resolved = self._resolve_onnx_path(model_name_or_path, "recognition")
        if not resolved or not Path(resolved).exists():
            raise FileNotFoundError(f"Model file not found: {model_name_or_path}")

        logger.info(f"🔄 Switching recognition model to: {resolved}")
        self.recognizer = FastArcFace(resolved)
        self.arcface_model_path = resolved
        self.active_specs["recognition_model"] = Path(resolved).name
        self.active_specs["recognition_path"] = resolved

    def _detect_landmarks_with_margin(self, img_bgr: np.ndarray) -> Tuple[Optional[np.ndarray], str]:
        """
        استخراج ۵ لندمارک RetinaFace با تراز دقیق؛ اگر تصویر از قبل کراپ نزدیک صورت بود،
        به‌جای Resize مستقیم بدون تراز، با حاشیه‌گذاری خنثی (Neutral Border Padding) زمینه تصویر را بازیابی می‌کنیم.
        """
        landmarks = self.detector.detect(img_bgr)
        if landmarks is not None:
            return landmarks, "retinaface_affine"

        h, w = img_bgr.shape[:2]
        if h < 20 or w < 20:
            return None, "invalid_dims"

        for pad_ratio in (0.45, 0.90):
            pad_x = max(16, int(w * pad_ratio))
            pad_y = max(16, int(h * pad_ratio))
            padded = cv2.copyMakeBorder(
                img_bgr,
                pad_y,
                pad_y,
                pad_x,
                pad_x,
                borderType=cv2.BORDER_CONSTANT,
                value=(104, 117, 123),
            )
            lmk = self.detector.detect(padded)
            if lmk is not None:
                lmk_orig = lmk.copy()
                lmk_orig[:, 0] -= float(pad_x)
                lmk_orig[:, 1] -= float(pad_y)
                return lmk_orig, f"retinaface_padded_{int(pad_ratio * 100)}_affine"

        return None, "no_landmarks"

    def extract_from_image_bytes(
        self,
        image_bytes: bytes,
        fallback_crop_resize: bool = False
    ) -> Tuple[Optional[np.ndarray], Dict[str, Any]]:
        """
        استخراج بردار ۵۱۲ بعدی نرمال‌شده از بایت‌های تصویر با تراز اجباری ۵ نقطه‌ای Umeyama (۱۱۲×۱۱۲).
        """
        nparr = np.frombuffer(image_bytes, np.uint8)
        img_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img_bgr is None:
            return None, {"error": "Invalid image data"}

        return self.extract_from_bgr(img_bgr, fallback_crop_resize=fallback_crop_resize)

    def extract_from_bgr(
        self,
        img_bgr: np.ndarray,
        fallback_crop_resize: bool = False
    ) -> Tuple[Optional[np.ndarray], Dict[str, Any]]:
        """پردازش تصویر BGR، استخراج ۵ لندمارک، تراز هندسی ۱۱۲×۱۱۲ و تولید بردار دقیق"""
        self._maybe_reload_models()

        if self.detector is None or self.recognizer is None:
            return None, {"error": "Embedding models are not loaded"}

        if img_bgr is None or img_bgr.size == 0:
            return None, {"error": "Empty image provided"}

        landmarks, method = self._detect_landmarks_with_margin(img_bgr)

        if landmarks is None:
            # مطابق هسته C++ جتسون و build_gallery_v4_optimized.py، تصویر فاقد ۵ لندمارک معتبر نباید با Resize بدون تراز وارد گالری شود
            h, w = img_bgr.shape[:2]
            logger.warning(f"⚠️ [EmbeddingService] No 5-point landmarks found in image ({w}x{h}); rejected for alignment safety.")
            return None, {"error": "هیچ چهره معتبری با لندمارک ۵ گانه یافت نشد"}

        aligned = align_face_pipeline(img_bgr, landmarks)
        if aligned is None:
            return None, {"error": "Affine alignment failed for detected landmarks"}

        emb = self.recognizer.get_embedding(aligned)

        return emb, {
            "aligned_face": aligned,
            "confidence": 0.95 if method == "retinaface_affine" else 0.90,
            "landmarks": landmarks.tolist(),
            "method": method,
            "detection_model": self.active_specs.get("detection_model"),
            "recognition_model": self.active_specs.get("recognition_model"),
        }

    @staticmethod
    def cosine_similarity(v1: np.ndarray, v2: np.ndarray) -> float:
        """محاسبه شباهت کسینوسی دو بردار نرمال‌شده"""
        if v1 is None or v2 is None:
            return 0.0
        return float(np.dot(v1, v2))


embedding_service = EmbeddingService()
