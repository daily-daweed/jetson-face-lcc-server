import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Query, status, WebSocket, WebSocketDisconnect, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import get_db, AsyncSessionLocal
from lcc_server.app.core.security import verify_password, create_access_token
from lcc_server.app.core.auth import (
    PUBLIC_EXACT_PATHS,
    PUBLIC_PREFIXES,
    TELEMETRY_PATH_RE,
    PAGE_PATHS,
    extract_token_from_request,
    resolve_active_user,
    check_api_rbac,
)
from lcc_server.app.db.init_db import init_database
from lcc_server.app.models.user import User
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.person import Person
from lcc_server.app.models.event import Event
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.models.rule import Rule
import json
from lcc_server.app.services.storage_service import storage_service
from lcc_server.app.services.tcp_ingestion import tcp_ingestion
from lcc_server.app.services.websocket_manager import ws_manager
from lcc_server.app.api.web_routes import router as web_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Ensure DB schema & seed data
    await init_database()
    
    # Startup: Synchronize Jetson Edge Gallery to LCC
    try:
        from lcc_server.app.services.gallery_sync_service import gallery_sync_service
        async with AsyncSessionLocal() as session:
            await gallery_sync_service.sync_jetson_gallery_to_lcc(session)
    except Exception as e:
        import logging
        logging.getLogger("lcc.main").error(f"Startup gallery sync error: {e}")

    # Startup: Launch TCP Socket Ingestion Server (Port 9000)
    asyncio.create_task(tcp_ingestion.start())
    
    yield
    
    # Shutdown: Stop TCP Server
    await tcp_ingestion.stop()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def auth_guard_middleware(request: Request, call_next):
    """کنترل مرکزی احراز هویت JWT و سطح دسترسی RBAC برای صفحات وب و اندپوینت‌های API"""
    if request.method == "OPTIONS":
        return await call_next(request)

    path = request.url.path
    if path in PUBLIC_EXACT_PATHS or path.startswith(PUBLIC_PREFIXES):
        return await call_next(request)

    if request.method == "POST" and TELEMETRY_PATH_RE.match(path):
        return await call_next(request)

    token = extract_token_from_request(request)
    user = await resolve_active_user(token)

    if path in PAGE_PATHS:
        if not user:
            return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
        role_up = (user.role or "").upper()
        if path == "/users" and role_up != "ADMIN":
            return RedirectResponse(url="/dashboard", status_code=status.HTTP_302_FOUND)
        if path == "/persons/enroll" and role_up not in ("ADMIN", "SUPERVISOR", "OPERATOR"):
            return RedirectResponse(url="/persons", status_code=status.HTTP_302_FOUND)
        request.state.user = user
        return await call_next(request)

    if path.startswith("/api/"):
        if not user:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "برای دسترسی به این بخش ابتدا وارد حساب کاربری شوید."}
            )
        rbac_err = check_api_rbac(request.method, path, user.role)
        if rbac_err:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": rbac_err}
            )
        request.state.user = user
        return await call_next(request)

    return await call_next(request)


# Static and Snapshot mounts
app.mount("/static", StaticFiles(directory=settings.APP_DIR / "static"), name="static")
app.mount("/storage", StaticFiles(directory=settings.STORAGE_DIR), name="storage")


# ==============================================================================
# Pydantic Schemas
# ==============================================================================
class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: Dict[str, Any]


class EventResponse(BaseModel):
    id: int
    timestamp: str
    camera_code: str
    recognition_status: str
    person_name: Optional[str]
    confidence: float
    quality_score: float
    spoof_score: float
    track_id: int
    snapshot_path: Optional[str]
    dwell_seconds: float


class AlarmResponse(BaseModel):
    id: int
    event_id: int
    severity: str
    status: str
    message: str
    created_at: str


# ==============================================================================
# API Endpoints
# ==============================================================================
@app.get("/")
async def root(request: Request):
    if "text/html" in request.headers.get("accept", ""):
        token = extract_token_from_request(request)
        target = "/dashboard" if await resolve_active_user(token) else "/login"
        return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
    return {
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "status": "OPERATIONAL",
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.get("/api/v1/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    cam_count = await db.scalar(select(func.count(Camera.id)))
    event_count = await db.scalar(select(func.count(Event.id)))
    alarm_count = await db.scalar(select(func.count(Alarm.id)))
    
    return {
        "status": "HEALTHY",
        "database": "CONNECTED (SQLite WAL)",
        "tcp_ingestion_port": settings.TCP_INGEST_PORT,
        "cameras_registered": cam_count,
        "total_events": event_count,
        "total_alarms": alarm_count,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.post("/api/v1/auth/login", response_model=LoginResponse)
async def login(req: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.username == req.username.strip().lower()))
    user = res.scalar_one_or_none()
    
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="نام کاربری یا رمز عبور نامعتبر است"
        )
    
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حساب کاربری غیرفعال شده است"
        )
    
    # Update last login
    user.last_login_at = datetime.now(timezone.utc)
    await db.commit()
    
    token = create_access_token({"sub": user.username, "role": user.role, "id": user.id})
    response.set_cookie(
        key="access_token",
        value=token,
        path="/",
        max_age=86400,
        samesite="lax",
        httponly=False,
    )
    return LoginResponse(
        access_token=token,
        user={
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role
        }
    )


@app.get("/api/v1/auth/me")
async def get_auth_me(request: Request):
    """اطلاعات کاربر احراز هویت‌شده فعلی بر اساس JWT معتبر"""
    user: Optional[User] = getattr(request.state, "user", None)
    if not user:
        token = extract_token_from_request(request)
        user = await resolve_active_user(token)
    if not user:
        raise HTTPException(status_code=401, detail="نشست کاربری نامعتبر است.")
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "is_active": user.is_active,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


@app.post("/api/v1/auth/logout")
async def logout(response: Response):
    """پاک‌سازی کوکی نشست کاربر"""
    response.delete_cookie(key="access_token", path="/")
    return {"status": "ok", "message": "خروج با موفقیت انجام شد."}


async def sync_pipeline_cameras(db: AsyncSession):
    """همگام‌سازی خودکار و پویای دوربین‌های فعال پایپ‌لاین با جدول دوربین‌های دیتابیس LCC"""
    try:
        cfg_p = Path(__file__).resolve().parent.parent.parent / "face_tracking" / "config.json"
        num_cams = 3
        if cfg_p.is_file():
            with open(cfg_p, "r", encoding="utf-8") as f:
                c = json.load(f)
            p_cfg = c.get("pipeline", {})
            urls = p_cfg.get("rtsp_urls", [])
            num_cams = len(urls) if urls else int(p_cfg.get("batch_size", 3))
        num_cams = max(1, min(num_cams, 16))

        # واکشی دستگاه لبه اصلی
        dev_res = await db.execute(select(EdgeDevice).order_by(EdgeDevice.id.desc()).limit(1))
        primary_dev = dev_res.scalar_one_or_none()
        primary_dev_id = primary_dev.id if primary_dev else None

        # بررسی و ایجاد/بروزرسانی دوربین‌های فعال (پیش‌فرض آفلاین تا زمان اتصال سوکت پایپ‌لاین)
        for i in range(num_cams):
            cam_code = f"cam_{i}"
            res = await db.execute(select(Camera).where(Camera.camera_code == cam_code))
            cam = res.scalar_one_or_none()
            stream_url = f"http://127.0.0.1:8080/stream?cam={cam_code}"
            
            if not cam:
                cam = Camera(
                    camera_code=cam_code,
                    name=f"دوربین {i + 1}" if i < 3 else "دوربین ۴ (وب‌کم)",
                    location=f"گیت ورودی {i + 1}" if i < 3 else "وب‌کم زنده لپ‌تاپ",
                    stream_url=stream_url,
                    is_active=True,
                    status="OFFLINE",
                    fps=0.0,
                    edge_device_id=primary_dev_id
                )
                db.add(cam)
            else:
                cam.is_active = True
                if not cam.stream_url or cam.stream_url.startswith("rtsp://"):
                    cam.stream_url = stream_url
                if primary_dev_id and not cam.edge_device_id:
                    cam.edge_device_id = primary_dev_id
                if i == 3 and "وب‌کم" not in (cam.name or ""):
                    cam.name = "دوربین ۴ (وب‌کم)"
                    cam.location = "وب‌کم زنده لپ‌تاپ"
                db.add(cam)

        # غیرفعال‌سازی دوربین‌های خارج از پایپ‌لاین جاری
        all_cams_res = await db.execute(select(Camera))
        for existing_cam in all_cams_res.scalars().all():
            code = existing_cam.camera_code or ""
            if code.startswith("cam_") and code[4:].isdigit():
                idx = int(code[4:])
                if idx >= num_cams and existing_cam.is_active:
                    existing_cam.is_active = False
                    existing_cam.status = "OFFLINE"
                    db.add(existing_cam)

        await db.commit()
    except Exception as e:
        import logging
        logging.getLogger("lcc.cameras").warning(f"Failed to auto-sync pipeline cameras: {e}")


@app.get("/api/v1/cameras")
async def list_cameras(db: AsyncSession = Depends(get_db)):
    # همگام‌سازی خودکار دوربین‌ها بر اساس تنظیمات واقعی پایپ‌لاین
    await sync_pipeline_cameras(db)
    
    # واکشی دستگاه‌های متصل برای ضمیمه اطلاعات لبه
    dev_res = await db.execute(select(EdgeDevice))
    devices_by_id = {d.id: d for d in dev_res.scalars().all()}

    res = await db.execute(select(Camera).where(Camera.is_active == True).order_by(Camera.camera_code))
    cameras = res.scalars().all()
    
    now = datetime.now(timezone.utc)
    out = []
    for c in cameras:
        s_url = c.stream_url
        if not s_url or s_url.startswith("rtsp://"):
            s_url = f"http://127.0.0.1:8080/stream?cam={c.camera_code}"
        
        dev = devices_by_id.get(c.edge_device_id)
        dev_online = False
        if dev and dev.last_heartbeat:
            dev_hb = dev.last_heartbeat
            if dev_hb.tzinfo is None:
                dev_hb = dev_hb.replace(tzinfo=timezone.utc)
            dev_online = (now - dev_hb).total_seconds() <= 20.0
            
        cam_online = False
        if dev_online and c.last_heartbeat:
            cam_hb = c.last_heartbeat
            if cam_hb.tzinfo is None:
                cam_hb = cam_hb.replace(tzinfo=timezone.utc)
            cam_online = (now - cam_hb).total_seconds() <= 20.0 and c.is_active

        cam_status = "ONLINE" if cam_online else "OFFLINE"

        out.append({
            "id": c.id,
            "camera_code": c.camera_code,
            "code": c.camera_code,
            "name": c.name,
            "location": c.location or c.name,
            "stream_url": s_url if cam_online else None,
            "status": cam_status,
            "fps": round(c.fps or 25.0, 1) if cam_online else 0.0,
            "edge_device_id": c.edge_device_id,
            "edge_device_name": dev.name if dev else "لپ‌تاپ تست و پایپ‌لاین (RTX 4060)",
            "edge_device_ip": dev.ip_address if dev else "127.0.0.1",
            "last_heartbeat": c.last_heartbeat.isoformat() if c.last_heartbeat else None
        })
    return out


@app.get("/api/v1/devices/tree")
async def get_devices_and_cameras_tree(db: AsyncSession = Depends(get_db)):
    """دریافت لیست سلسله‌مراتبی تو در تو: دستگاه‌های متصل -> دوربین‌های متصل به هر دستگاه"""
    await sync_pipeline_cameras(db)

    res_dev = await db.execute(select(EdgeDevice).order_by(EdgeDevice.id))
    devices = res_dev.scalars().all()

    res_cam = await db.execute(select(Camera).where(Camera.is_active == True).order_by(Camera.camera_code))
    cameras = res_cam.scalars().all()

    now = datetime.now(timezone.utc)
    dev_online_map = {}
    for d in devices:
        if d.last_heartbeat:
            dev_hb = d.last_heartbeat
            if dev_hb.tzinfo is None:
                dev_hb = dev_hb.replace(tzinfo=timezone.utc)
            dev_online_map[d.id] = (now - dev_hb).total_seconds() <= 20.0
        else:
            dev_online_map[d.id] = False

    cams_by_device: Dict[int, List[Dict[str, Any]]] = {}
    unassigned_cams: List[Dict[str, Any]] = []

    for c in cameras:
        s_url = c.stream_url
        if not s_url or s_url.startswith("rtsp://"):
            s_url = f"http://127.0.0.1:8080/stream?cam={c.camera_code}"
        
        dev_is_online = dev_online_map.get(c.edge_device_id, False)
        cam_online = False
        if dev_is_online and c.last_heartbeat:
            cam_hb = c.last_heartbeat
            if cam_hb.tzinfo is None:
                cam_hb = cam_hb.replace(tzinfo=timezone.utc)
            cam_online = (now - cam_hb).total_seconds() <= 20.0 and c.is_active

        cam_status = "ONLINE" if cam_online else "OFFLINE"

        cam_info = {
            "id": c.id,
            "camera_code": c.camera_code,
            "code": c.camera_code,
            "name": c.name,
            "location": c.location or c.name,
            "stream_url": s_url if cam_online else None,
            "status": cam_status,
            "fps": round(c.fps or 25.0, 1) if cam_online else 0.0
        }
        if c.edge_device_id:
            cams_by_device.setdefault(c.edge_device_id, []).append(cam_info)
        else:
            unassigned_cams.append(cam_info)

    tree = []
    for d in devices:
        d_online = dev_online_map.get(d.id, False)
        tree.append({
            "id": d.id,
            "device_id": d.id,
            "name": d.name,
            "device_name": d.name,
            "device_model": getattr(d, 'model_type', None) or "NVIDIA Jetson / Edge",
            "model_type": getattr(d, 'model_type', None) or "NVIDIA Jetson / Edge",
            "ip_address": d.ip_address,
            "status": "ONLINE" if d_online else "OFFLINE",
            "cameras": cams_by_device.get(d.id, [])
        })

    if unassigned_cams:
        tree.append({
            "id": 0,
            "device_id": 0,
            "name": "سایر دوربین‌های پایپ‌لاین",
            "device_name": "پایپ‌لاین لبه",
            "device_model": "Edge Pipeline",
            "ip_address": "127.0.0.1",
            "status": "OFFLINE",
            "cameras": unassigned_cams
        })

    return tree


@app.post("/api/v1/cameras/sync")
async def trigger_camera_sync(db: AsyncSession = Depends(get_db)):
    """اندپوینت دستی جهت بروزرسانی و سینک آنی دوربین‌های پایپ‌لاین با سرور LCC"""
    await sync_pipeline_cameras(db)
    return {"status": "ok", "message": "لیست دوربین‌ها با پایپ‌لاین همگام‌سازی شد."}


class CameraZonePolicy(BaseModel):
    allow_personnel: bool = True
    allowed_watchlists: List[str] = ["STAFF", "VIP"]


class RestrictedZoneConfig(BaseModel):
    is_active: bool = True
    restricted_cameras: List[str] = ["cam_2"]
    allow_personnel: bool = True
    allowed_watchlists: List[str] = ["STAFF", "VIP"]
    camera_policies: Dict[str, CameraZonePolicy] = {}
    severity: str = "CRITICAL"


def _normalize_restricted_zone_params(
    restricted_cameras: List[str],
    default_allow: bool,
    default_wls: List[str],
    raw_policies: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """نرمال‌سازی تنظیمات زون غیرمجاز با پشتیبانی از سیاست دسترسی مجزا برای هر دوربین"""
    seen_cams = set()
    norm_cams: List[str] = []
    for c in restricted_cameras or []:
        c_str = str(c).strip()
        c_low = c_str.lower()
        if c_low and c_low not in seen_cams:
            seen_cams.add(c_low)
            norm_cams.append(c_str)

    norm_default_wls: List[str] = []
    for w in default_wls or []:
        w_up = str(w).strip().upper()
        if w_up and w_up != "BLACKLIST" and w_up not in norm_default_wls:
            norm_default_wls.append(w_up)

    camera_policies: Dict[str, Dict[str, Any]] = {}
    for k, v in (raw_policies or {}).items():
        cam_key = str(k).strip().lower()
        if not cam_key:
            continue
        if isinstance(v, BaseModel):
            v_dict = v.model_dump()
        elif isinstance(v, dict):
            v_dict = v
        else:
            continue
        pol_allow = bool(v_dict.get("allow_personnel", default_allow))
        pol_wls: List[str] = []
        raw_pol_wls = v_dict.get("allowed_watchlists", norm_default_wls)
        for w in raw_pol_wls or []:
            w_up = str(w).strip().upper()
            if w_up and w_up != "BLACKLIST" and w_up not in pol_wls:
                pol_wls.append(w_up)
        camera_policies[cam_key] = {
            "allow_personnel": pol_allow,
            "allowed_watchlists": pol_wls,
        }

    for c_str in norm_cams:
        c_low = c_str.lower()
        if c_low not in camera_policies:
            camera_policies[c_low] = {
                "allow_personnel": bool(default_allow),
                "allowed_watchlists": list(norm_default_wls),
            }

    return {
        "restricted_cameras": norm_cams,
        "allow_personnel": bool(default_allow),
        "allowed_watchlists": norm_default_wls,
        "camera_policies": camera_policies,
    }


@app.get("/api/v1/rules/restricted_zone")
async def get_restricted_zone_rule(db: AsyncSession = Depends(get_db)):
    """دریافت آخرین تنظیمات زون‌های حساس و تردد غیرمجاز به تفکیک هر دوربین"""
    res = await db.execute(select(Rule).where(Rule.rule_type == "RESTRICTED_ZONE"))
    rule = res.scalar_one_or_none()
    if not rule:
        normalized = _normalize_restricted_zone_params(
            ["cam_2"], True, ["STAFF", "VIP"], {}
        )
        return {
            "is_active": True,
            **normalized,
            "severity": "CRITICAL"
        }
    params = {}
    try:
        params = json.loads(rule.parameters_json or "{}")
    except Exception:
        pass
    normalized = _normalize_restricted_zone_params(
        params.get("restricted_cameras", ["cam_2"]),
        params.get("allow_personnel", True),
        params.get("allowed_watchlists", ["STAFF", "VIP"]),
        params.get("camera_policies", {}),
    )
    return {
        "id": rule.id,
        "is_active": rule.is_active,
        **normalized,
        "severity": rule.severity
    }


@app.put("/api/v1/rules/restricted_zone")
async def update_restricted_zone_rule(req: RestrictedZoneConfig, db: AsyncSession = Depends(get_db)):
    """ذخیره و بروزرسانی تنظیمات زون‌های ممنوعه و حساس به تفکیک هر دوربین"""
    res = await db.execute(select(Rule).where(Rule.rule_type == "RESTRICTED_ZONE"))
    rule = res.scalar_one_or_none()
    normalized = _normalize_restricted_zone_params(
        req.restricted_cameras,
        req.allow_personnel,
        req.allowed_watchlists,
        req.camera_policies,
    )
    params_str = json.dumps(normalized, ensure_ascii=False)
    if not rule:
        rule = Rule(
            name="هشدار تردد در زون غیرمجاز",
            rule_type="RESTRICTED_ZONE",
            severity=req.severity,
            parameters_json=params_str,
            is_active=req.is_active
        )
        db.add(rule)
    else:
        rule.is_active = req.is_active
        rule.severity = req.severity
        rule.parameters_json = params_str
        db.add(rule)

    await db.commit()
    return {
        "status": "ok",
        "message": "تنظیمات زون غیرمجاز با موفقیت ذخیره شد.",
        "config": {
            "is_active": rule.is_active,
            **normalized,
            "severity": rule.severity
        }
    }


class CameraUpdateRequest(BaseModel):
    location: str
    name: Optional[str] = None
    stream_url: Optional[str] = None
    is_active: Optional[bool] = True


@app.put("/api/v1/cameras/{camera_id}")
async def update_camera(camera_id: int, req: CameraUpdateRequest, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Camera).where(Camera.id == camera_id))
    cam = res.scalar_one_or_none()
    if not cam:
        raise HTTPException(status_code=404, detail="دوربین یافت نشد")
    
    if req.location is not None:
        cam.location = req.location.strip()
    if req.name is not None and req.name.strip():
        cam.name = req.name.strip()
    if req.stream_url is not None:
        cam.stream_url = req.stream_url.strip()
    if req.is_active is not None:
        cam.is_active = req.is_active
        
    await db.commit()
    await db.refresh(cam)
    return {
        "id": cam.id,
        "camera_code": cam.camera_code,
        "name": cam.name,
        "location": cam.location,
        "stream_url": cam.stream_url,
        "is_active": cam.is_active,
        "status": cam.status
    }


@app.get("/api/v1/events")
async def list_events(
    camera_code: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    recognition_status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db)
):
    from sqlalchemy import or_
    from sqlalchemy.orm import selectinload
    stmt = (
        select(Event)
        .outerjoin(Person, Event.person_id == Person.id)
        .options(
            selectinload(Event.camera),
            selectinload(Event.person).selectinload(Person.watchlist),
            selectinload(Event.anonymous_cluster),
        )
        .order_by(desc(Event.timestamp))
    )

    eff_status = status_filter or recognition_status
    if camera_code:
        stmt = stmt.where(Event.camera_code == camera_code)
    if eff_status and eff_status.upper() != "ALL":
        stmt = stmt.where(Event.recognition_status == eff_status.upper())
    if search:
        s = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Event.person_name.ilike(s),
                Person.full_name.ilike(s),
                Person.person_code.ilike(s),
            )
        )

    stmt = stmt.limit(limit).offset(offset)
    res = await db.execute(stmt)
    events = res.scalars().all()

    out = []
    for e in events:
        wl_code = e.recognition_status or "UNKNOWN"
        wl_color = "#f59e0b"
        p_avatar = None
        if e.person:
            p_avatar = f"/storage/{e.person.avatar_path}" if e.person.avatar_path else None
            if e.person.watchlist:
                wl_code = e.person.watchlist.code
                wl_color = e.person.watchlist.color_hex or ("#ef4444" if wl_code == "BLACKLIST" else "#10b981")
            elif e.person.person_code and e.person.person_code.upper().startswith("BLK-"):
                wl_code = "BLACKLIST"
                wl_color = "#ef4444"
            elif e.recognition_status == "KNOWN":
                wl_code = "STAFF"
                wl_color = "#10b981"
        elif e.recognition_status == "SPOOF":
            wl_color = "#ef4444"
        elif e.recognition_status == "COVERED":
            wl_color = "#f97316"
        elif e.recognition_status == "BLACKLIST":
            wl_color = "#ef4444"

        snap_url = f"/storage/{e.snapshot_path}" if e.snapshot_path else None
        raw_url = storage_service.resolve_event_raw_url(e.snapshot_path, e.raw_metadata)
        bbox_list = storage_service.parse_bbox_list(e.bbox, e.raw_metadata)
        frame_w, frame_h = storage_service.extract_frame_size(e.raw_metadata)
        cluster_avatar = e.anonymous_cluster.representative_avatar_path if e.anonymous_cluster else None
        crop_url = storage_service.resolve_event_crop_url(
            event_id=e.id,
            snapshot_path=e.snapshot_path,
            raw_metadata=e.raw_metadata,
            bbox_list=bbox_list,
            cluster_avatar_path=cluster_avatar,
        )
        out.append({
            "id": e.id,
            "timestamp": e.timestamp.isoformat(),
            "camera_code": e.camera_code,
            "camera_name": (e.camera.location or e.camera.name) if e.camera else e.camera_code,
            "recognition_status": e.recognition_status,
            "person_id": e.person_id,
            "person_code": e.person.person_code if e.person else None,
            "person_name": (e.person.full_name if e.person else None) or e.person_name,
            "person_avatar": p_avatar,
            "crop_url": crop_url,
            "watchlist_code": wl_code,
            "watchlist_color": wl_color,
            "confidence": e.confidence,
            "quality_score": e.quality_score,
            "spoof_score": e.spoof_score,
            "track_id": e.track_id,
            "bbox": bbox_list,
            "frame_width": frame_w or None,
            "frame_height": frame_h or None,
            "snapshot_path": raw_url or snap_url,
            "snapshot_url": raw_url or snap_url,
            "raw_snapshot_url": raw_url or snap_url,
            "full_snapshot_url": snap_url,
            "dwell_seconds": e.dwell_seconds
        })
    return out


@app.get("/api/v1/events/{event_id}/face-crop")
async def get_event_face_crop(
    event_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Serve exact cropped face JPEG for an event (using stored _crop_path or live crop via bbox)."""
    from sqlalchemy.orm import selectinload

    res = await db.execute(
        select(Event)
        .options(selectinload(Event.anonymous_cluster))
        .where(Event.id == event_id)
    )
    ev = res.scalar_one_or_none()
    if not ev:
        raise HTTPException(status_code=404, detail="Event not found")

    cluster_avatar = ev.anonymous_cluster.representative_avatar_path if ev.anonymous_cluster else None
    jpeg_bytes = storage_service.extract_face_crop_bytes(
        snapshot_path=ev.snapshot_path,
        bbox_str=ev.bbox,
        raw_metadata=ev.raw_metadata,
        cluster_avatar_path=cluster_avatar,
    )
    if not jpeg_bytes:
        raise HTTPException(status_code=404, detail="Face crop image unavailable")

    return Response(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _infer_alarm_rule_type(alarm: Alarm) -> str:
    """استخراج نوع قانون مرتبط با آلارم از روی رابطه Rule یا متن پیام"""
    if alarm.rule and alarm.rule.rule_type:
        return alarm.rule.rule_type
    msg = alarm.message or ""
    if "لیست سیاه" in msg or "تحت نظر" in msg:
        return "BLACKLIST"
    if "زون" in msg or "ممنوعه" in msg or "محوطه" in msg:
        return "RESTRICTED_ZONE"
    if "جعل" in msg or "تقلب" in msg or "اسپوف" in msg:
        return "SPOOF"
    if "ماسک" in msg or "پوشانده" in msg:
        return "COVERED_FACE"
    if "ساعت اداری" in msg or "غیراداری" in msg:
        return "AFTER_HOURS"
    if "پرسه" in msg or "توقف" in msg:
        return "LOITERING"
    return "CUSTOM"


@app.get("/api/v1/alarms/summary")
async def get_alarms_summary(db: AsyncSession = Depends(get_db)):
    """خلاصه آمار وضعیت آلارم‌ها و تفکیک شدت برای نمایش در داشبورد و مرکز هشدارها"""
    unread_total = await db.scalar(select(func.count(Alarm.id)).where(Alarm.status == "UNREAD")) or 0
    critical_unread = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD", Alarm.severity == "CRITICAL")
    ) or 0
    warning_unread = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD", Alarm.severity == "WARNING")
    ) or 0
    info_unread = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status == "UNREAD", Alarm.severity == "INFO")
    ) or 0
    acknowledged_total = await db.scalar(
        select(func.count(Alarm.id)).where(Alarm.status.in_(["ACKNOWLEDGED", "RESOLVED"]))
    ) or 0
    total_alarms = await db.scalar(select(func.count(Alarm.id))) or 0

    return {
        "unread_total": unread_total,
        "critical_unread": critical_unread,
        "warning_unread": warning_unread,
        "info_unread": info_unread,
        "acknowledged_total": acknowledged_total,
        "total_alarms": total_alarms,
    }


@app.get("/api/v1/alarms")
async def list_alarms(
    status_filter: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    rule_type: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db)
):
    from sqlalchemy.orm import selectinload
    stmt = (
        select(Alarm)
        .outerjoin(Rule, Alarm.rule_id == Rule.id)
        .options(
            selectinload(Alarm.rule),
            selectinload(Alarm.event).selectinload(Event.camera),
            selectinload(Alarm.event).selectinload(Event.person),
        )
        .order_by(desc(Alarm.created_at), desc(Alarm.id))
    )
    if status_filter and status_filter.upper() != "ALL":
        norm_status = status_filter.upper()
        if norm_status == "ACKNOWLEDGED":
            stmt = stmt.where(Alarm.status.in_(["ACKNOWLEDGED", "RESOLVED"]))
        else:
            stmt = stmt.where(Alarm.status == norm_status)
    if severity and severity.upper() != "ALL":
        stmt = stmt.where(Alarm.severity == severity.upper())
    if rule_type and rule_type.upper() != "ALL":
        stmt = stmt.where(Rule.rule_type == rule_type.upper())

    stmt = stmt.limit(limit)
    res = await db.execute(stmt)
    alarms = res.scalars().all()

    return [
        {
            "id": a.id,
            "event_id": a.event_id,
            "severity": a.severity,
            "status": a.status,
            "message": a.message,
            "rule_type": _infer_alarm_rule_type(a),
            "rule_name": a.rule.name if a.rule else "قانون امنیتی",
            "camera_code": a.event.camera_code if a.event else None,
            "camera_name": (
                (a.event.camera.location or a.event.camera.name)
                if (a.event and a.event.camera)
                else (a.event.camera_code if a.event else "گیت")
            ),
            "person_name": (
                (a.event.person.full_name if a.event.person else None)
                or a.event.person_name
            ) if a.event else None,
            "recognition_status": a.event.recognition_status if a.event else None,
            "confidence": (
                int(round(a.event.confidence * 100))
                if (a.event and a.event.confidence is not None and a.event.confidence <= 1.0)
                else (int(round(a.event.confidence)) if (a.event and a.event.confidence is not None) else None)
            ),
            "quality_score": (
                int(round(a.event.quality_score * 100))
                if (a.event and a.event.quality_score is not None and a.event.quality_score <= 1.0)
                else (int(round(a.event.quality_score)) if (a.event and a.event.quality_score is not None) else None)
            ),
            "spoof_score": round(a.event.spoof_score, 2) if (a.event and a.event.spoof_score is not None) else 0.0,
            "dwell_seconds": a.event.dwell_seconds if a.event else 0,
            "snapshot_url": f"/storage/{a.event.snapshot_path}" if (a.event and a.event.snapshot_path) else None,
            "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
            "notes": a.notes,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in alarms
    ]


@app.websocket("/ws/live")
async def websocket_live_hub(websocket: WebSocket):
    """Real-time surveillance HUD WebSocket hub."""
    ws_tok = websocket.cookies.get("access_token") or websocket.query_params.get("token")
    ws_user = await resolve_active_user(ws_tok)
    if not ws_user:
        await websocket.close(code=4401)
        return

    await ws_manager.connect(websocket)
    try:
        while True:
            # Keep-alive receive
            _ = await websocket.receive_text()
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception:
        await ws_manager.disconnect(websocket)


# Mount Web Routes (HTML Views) & API Routers
from lcc_server.app.api.person_routes import router as person_router
from lcc_server.app.api.cluster_routes import router as cluster_router
from lcc_server.app.api.report_routes import router as report_router
from lcc_server.app.api.rule_routes import router as rule_router
from lcc_server.app.api.fleet_routes import router as fleet_router
from lcc_server.app.api.user_routes import router as user_router

app.include_router(person_router)
app.include_router(cluster_router)
app.include_router(report_router)
app.include_router(rule_router)
app.include_router(fleet_router)
app.include_router(user_router)
app.include_router(web_router)


