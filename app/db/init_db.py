import asyncio
import json
import logging
from sqlalchemy import select
from lcc_server.app.core.database import engine, Base, AsyncSessionLocal
from lcc_server.app.core.security import get_password_hash
from lcc_server.app.models.user import User
from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.rule import Rule
from lcc_server.app.models.person import Person, PersonEmbedding
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.models.event import Event
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.pending_sync import PendingEdgeSync

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("lcc.init_db")


async def init_database():
    """Create all SQLite tables and seed default baseline data."""
    logger.info("🛠️ Creating all database tables with SQLite WAL mode...")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # اعمال خودکار ستون‌های جدید روی دیتابیس موجود در صورت عدم وجود
        from sqlalchemy import text
        for col_name, col_type in [
            ("fps", "REAL DEFAULT 30.0"),
            ("resolution", "TEXT DEFAULT '1920x1080'"),
            ("bitrate_kbps", "INTEGER DEFAULT 4096"),
            ("codec", "TEXT DEFAULT 'H.264 / NVDEC'"),
            ("edge_device_id", "INTEGER REFERENCES edge_devices(id)")
        ]:
            try:
                await conn.execute(text(f"ALTER TABLE cameras ADD COLUMN {col_name} {col_type}"))
            except Exception:
                pass  # ستون از قبل وجود دارد
    logger.info("✅ Database schema created successfully.")

    async with AsyncSessionLocal() as session:
        try:
            # 1. Seed Default Watchlists
            default_watchlists = [
                {"code": "BLACKLIST", "name": "لیست سیاه امنیتی", "color_hex": "#ef4444", "severity_level": 3, "description": "افراد غیرمجاز، مظنون و ممنوع‌الورود"},
                {"code": "VIP", "name": "مهمانان ویژه و مدیران", "color_hex": "#8b5cf6", "severity_level": 1, "description": "مدیران ارشد و مهمانان ویژه"},
                {"code": "STAFF", "name": "پرسنل و کارکنان رسمی", "color_hex": "#10b981", "severity_level": 0, "description": "کارمندان و پرسنل رسمی سازمان"},
                {"code": "CONTRACTOR", "name": "پیمانکاران و نیروهای موقت", "color_hex": "#f59e0b", "severity_level": 1, "description": "نیروهای خدماتی و پروژه‌ای موقت"},
                {"code": "GUEST", "name": "مهمانان عادی", "color_hex": "#6b7280", "severity_level": 0, "description": "ارباب رجوع و مراجعین عادی"},
            ]
            for wl in default_watchlists:
                res = await session.execute(select(Watchlist).where(Watchlist.code == wl["code"]))
                if not res.scalar_one_or_none():
                    session.add(Watchlist(**wl))
            logger.info("✅ Default watchlists seeded.")

            # 2. Seed Default Edge Devices (Real Host Runner / Jetson)
            default_edge_devices = [
                {
                    "device_id": "jetson_edge",
                    "name": "سامانه پردازش لبه (ورک‌استیشن میزبان)",
                    "model_type": "NVIDIA RTX Edge Host (RTX 4060 Laptop GPU)",
                    "ip_address": "127.0.0.1",
                    "mac_address": "00:E0:4C:68:01:23",
                    "status": "OFFLINE",
                    "gpu_temp": 0.0,
                    "gpu_usage_pct": 0.0,
                    "cpu_temp": 0.0,
                    "cpu_usage_pct": 0.0,
                    "ram_usage_mb": 0,
                    "ram_total_mb": 15779,
                    "power_watts": 0.0,
                    "deepstream_fps": 0.0,
                    "firmware_version": "Ubuntu 24.04 LTS / CUDA 12.8 / DeepStream 8.0",
                    "description": "نود پردازش محلی با دوربین‌های زنده و پایپ‌لاین تشخیص چهره"
                }
            ]
            device_map = {}
            for dev in default_edge_devices:
                res = await session.execute(select(EdgeDevice).where(EdgeDevice.device_id == dev["device_id"]))
                existing = res.scalar_one_or_none()
                if not existing:
                    new_dev = EdgeDevice(**dev)
                    session.add(new_dev)
                    await session.flush()
                    device_map[dev["device_id"]] = new_dev.id
                else:
                    device_map[dev["device_id"]] = existing.id
            logger.info("✅ Default Jetson Edge Devices seeded.")

            # 3. Seed Default Cameras (cam_0, cam_1, cam_2) mapped to jetson_edge
            default_cameras = [
                {
                    "camera_code": "cam_0",
                    "name": "دوربین گیت ورودی ۱",
                    "stream_url": "http://127.0.0.1:8080/stream?cam=cam_0",
                    "location": "ورودی اصلی",
                    "edge_device_id": device_map.get("jetson_edge"),
                    "fps": 30.0,
                    "resolution": "1920x1080 @ 30fps",
                    "bitrate_kbps": 4096,
                    "codec": "H.264 / NVDEC"
                },
                {
                    "camera_code": "cam_1",
                    "name": "دوربین گیت ورودی ۲",
                    "stream_url": "http://127.0.0.1:8080/stream?cam=cam_1",
                    "location": "ورودی پرسنل",
                    "edge_device_id": device_map.get("jetson_edge"),
                    "fps": 30.0,
                    "resolution": "1920x1080 @ 30fps",
                    "bitrate_kbps": 4096,
                    "codec": "H.264 / NVDEC"
                },
                {
                    "camera_code": "cam_2",
                    "name": "دوربین لابی و سالن انتظار",
                    "stream_url": "http://127.0.0.1:8080/stream?cam=cam_2",
                    "location": "لابی همکف",
                    "edge_device_id": device_map.get("jetson_edge"),
                    "fps": 30.0,
                    "resolution": "1920x1080 @ 30fps",
                    "bitrate_kbps": 3840,
                    "codec": "H.264 / NVDEC"
                }
            ]
            for cam in default_cameras:
                res = await session.execute(select(Camera).where(Camera.camera_code == cam["camera_code"]))
                existing_cam = res.scalar_one_or_none()
                if not existing_cam:
                    session.add(Camera(**cam, status="ONLINE"))
                else:
                    # بروزرسانی ارجاع لبه و آدرس استریم HTTP قابل نمایش در مرورگر
                    if not existing_cam.stream_url or existing_cam.stream_url.startswith("rtsp://"):
                        existing_cam.stream_url = cam["stream_url"]
                    if cam.get("edge_device_id"):
                        existing_cam.edge_device_id = cam["edge_device_id"]
                        if not existing_cam.fps:
                            existing_cam.fps = cam.get("fps", 30.0)
                        if not existing_cam.resolution:
                            existing_cam.resolution = cam.get("resolution", "1920x1080 @ 30fps")
                        if not existing_cam.codec:
                            existing_cam.codec = cam.get("codec", "H.264 / NVDEC")
            logger.info("✅ Default cameras seeded and mapped to Edge Devices.")

            # 3. Seed Default System Users
            default_users = [
                {
                    "username": "admin",
                    "password_hash": get_password_hash("admin123"),
                    "full_name": "مدیر کل سامانه",
                    "role": "ADMIN",
                    "is_active": True
                },
                {
                    "username": "operator",
                    "password_hash": get_password_hash("operator123"),
                    "full_name": "اپراتور ارشد مانیتورینگ",
                    "role": "OPERATOR",
                    "is_active": True
                }
            ]
            for usr in default_users:
                res = await session.execute(select(User).where(User.username == usr["username"]))
                if not res.scalar_one_or_none():
                    session.add(User(**usr))
            logger.info("✅ Default users seeded (admin / admin123).")

            # 4. Seed Security Rules
            default_rules = [
                {"name": "هشدار ورود افراد لیست سیاه", "rule_type": "BLACKLIST", "severity": "CRITICAL", "parameters_json": "{}", "is_active": True},
                {"name": "هشدار تردد در زون غیرمجاز", "rule_type": "RESTRICTED_ZONE", "severity": "CRITICAL", "parameters_json": json.dumps({"restricted_cameras": ["cam_2"], "allow_personnel": True, "allowed_watchlists": ["STAFF", "VIP"]}), "is_active": True},
                {"name": "هشدار تلاش جعل هویت (ضد اسپوفینگ)", "rule_type": "SPOOF", "severity": "WARNING", "parameters_json": "{\"threshold\": 0.7}", "is_active": True},
                {"name": "هشدار چهره پوشانده شده یا ماسک‌زده", "rule_type": "COVERED_FACE", "severity": "WARNING", "parameters_json": "{}", "is_active": True},
                {"name": "هشدار تردد خارج از ساعت اداری", "rule_type": "AFTER_HOURS", "severity": "WARNING", "parameters_json": "{\"start\": \"20:00\", \"end\": \"06:00\"}", "is_active": False},
                {"name": "هشدار توقف طولانی و پرسه زدن", "rule_type": "LOITERING", "severity": "INFO", "parameters_json": "{\"max_seconds\": 30}", "is_active": False},
            ]
            for rule in default_rules:
                res = await session.execute(select(Rule).where(Rule.rule_type == rule["rule_type"]))
                existing_rule = res.scalar_one_or_none()
                if not existing_rule:
                    session.add(Rule(**rule))
                else:
                    if existing_rule.is_active is None:
                        existing_rule.is_active = rule["is_active"]
                    if not existing_rule.parameters_json:
                        existing_rule.parameters_json = rule["parameters_json"]
            logger.info("✅ Default security rules seeded and synchronized.")

            await session.commit()
            logger.info("🎉 Database initialization completed successfully!")
        except Exception as e:
            await session.rollback()
            logger.error(f"❌ Error seeding database: {e}", exc_info=True)


if __name__ == "__main__":
    asyncio.run(init_database())

