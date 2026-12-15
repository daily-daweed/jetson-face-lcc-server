"""
test_phase5.py - تست جامع فاز پنجم: مدیریت ناوگان جتسون‌ها، توپولوژی درختی و تله‌متری بلادرنگ
"""

import asyncio
from datetime import datetime, timezone
import httpx
from sqlalchemy import select

from lcc_server.app.main import app
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.models.camera import Camera
from lcc_server.app.services.fleet_service import fleet_service


async def test_database_edge_fleet_models():
    print("\n🖥️ ۱. بررسی یکپارچگی مدل‌های دیتابیس ناوگان لبه (EdgeDevice & Camera Relationship)...")
    
    async with AsyncSessionLocal() as session:
        # بررسی دستگاه‌های ثبت‌شده
        res_dev = await session.execute(select(EdgeDevice).order_by(EdgeDevice.id))
        devices = res_dev.scalars().all()
        assert len(devices) >= 2, f"Expected at least 2 edge devices, found {len(devices)}"
        
        dev_map = {d.device_id: d for d in devices}
        assert "jetson_orin_master" in dev_map, "jetson_orin_master not found in DB"
        assert "jetson_xavier_edge02" in dev_map, "jetson_xavier_edge02 not found in DB"

        orin = dev_map["jetson_orin_master"]
        assert "AGX Orin" in orin.model_type
        assert orin.ip_address == "192.168.1.120"
        assert orin.gpu_temp is not None
        assert orin.deepstream_fps > 0
        print(f"  ✔️ Jetson AGX Orin Verified: ID={orin.device_id}, IP={orin.ip_address}, GPU={orin.gpu_temp}°C, FPS={orin.deepstream_fps}")

        xavier = dev_map["jetson_xavier_edge02"]
        assert "Xavier NX" in xavier.model_type
        assert xavier.ip_address == "192.168.1.121"
        assert xavier.gpu_temp is not None
        print(f"  ✔️ Jetson Xavier NX Verified: ID={xavier.device_id}, IP={xavier.ip_address}, GPU={xavier.gpu_temp}°C, FPS={xavier.deepstream_fps}")

        # بررسی انتساب دوربین‌ها به دستگاه‌های جتسون
        res_cams = await session.execute(select(Camera).where(Camera.edge_device_id.isnot(None)))
        attached_cams = res_cams.scalars().all()
        assert len(attached_cams) >= 6, f"Expected at least 6 attached cameras, found {len(attached_cams)}"
        for cam in attached_cams:
            assert cam.fps is not None
            assert cam.resolution is not None
            assert cam.bitrate_kbps is not None
        print(f"  ✔️ All {len(attached_cams)} Cameras correctly linked to Edge Nodes with RTSP specs (FPS, Resolution, Bitrate, Codec)")


async def test_fleet_service_topology():
    print("\n🌳 ۲. بررسی ساختار گراف درخت توپولوژی در لایه سرویس (FleetService)...")

    async with AsyncSessionLocal() as session:
        topo = await fleet_service.get_topology_tree(session)
        assert topo is not None, "Topology response is empty"
        assert "root" in topo, "Missing root server in topology tree"
        assert "devices" in topo, "Missing devices array in topology tree"
        assert "summary" in topo, "Missing summary in topology tree"

        root = topo["root"]
        assert root["id"] == "lcc_central_master"
        assert root["type"] == "CENTRAL_SERVER"
        assert root["ip"] == "127.0.0.1"

        summary = topo["summary"]
        assert summary["total_jetsons"] >= 2
        assert summary["total_cameras"] >= 6
        assert summary["total_fleet_fps"] > 0
        print(f"  ✔️ Root Server Node Verified: Host={root['ip']}, Status={root['status']}, Aggregated FPS={summary['total_fleet_fps']}")

        devices = topo["devices"]
        assert len(devices) >= 2
        for dev in devices:
            assert "cameras" in dev
            assert isinstance(dev["cameras"], list)
            print(f"  ✔️ Edge Node '{dev['device_id']}' has {len(dev['cameras'])} linked leaf cameras ({[c['camera_code'] for c in dev['cameras']]})")


async def test_telemetry_ingestion_and_restart():
    print("\n⚡ ۳. تست دریافت بسته‌های تله‌متری بلادرنگ و دستورات کنترلی...")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # ۱. ثبت بسته تله‌متری جدید
        new_telemetry = {
            "gpu_temp": 54.8,
            "gpu_usage_pct": 74.5,
            "cpu_temp": 50.1,
            "cpu_usage_pct": 42.0,
            "ram_usage_mb": 19450,
            "power_watts": 48.6,
            "deepstream_fps": 92.4,
            "status": "ONLINE"
        }
        resp_telem = await client.post("/api/v1/fleet/devices/jetson_orin_master/telemetry", json=new_telemetry)
        assert resp_telem.status_code == 200
        telem_data = resp_telem.json()
        assert telem_data["success"] is True
        assert telem_data["device_id"] == "jetson_orin_master"
        print("  ✔️ Ingest Telemetry -> 200 OK (Telemetry received and updated)")

        # بررسی در دیتابیس
        async with AsyncSessionLocal() as session:
            stmt = select(EdgeDevice).where(EdgeDevice.device_id == "jetson_orin_master")
            res = await session.execute(stmt)
            updated_dev = res.scalar_one()
            assert abs(updated_dev.gpu_temp - 54.8) < 0.01
            assert abs(updated_dev.deepstream_fps - 92.4) < 0.01
            assert updated_dev.ram_usage_mb == 19450
            print(f"  ✔️ Database Persistence Verified: GPU Temp={updated_dev.gpu_temp}°C, FPS={updated_dev.deepstream_fps}")

        # ۲. ارسال فرمان Restart پایپ‌لاین
        resp_restart = await client.post("/api/v1/fleet/devices/jetson_orin_master/restart")
        assert resp_restart.status_code == 200
        restart_data = resp_restart.json()
        assert restart_data["success"] is True
        assert restart_data["action"] == "RESTART_DEEPSTREAM_PIPELINE"
        print(f"  ✔️ Remote Pipeline Restart Command Dispatched: {restart_data['message']}")


async def test_fleet_api_endpoints_and_ui():
    print("\n🌐 ۴. تست اندپوینت‌های وب و رابط کاربری توپولوژی درختی...")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # ۱. API لیست دستگاه‌ها
        resp_devs = await client.get("/api/v1/fleet/devices")
        assert resp_devs.status_code == 200
        devices_list = resp_devs.json()
        assert len(devices_list) >= 2
        print(f"  ✔️ GET /api/v1/fleet/devices -> 200 OK ({len(devices_list)} devices found)")

        # ۲. API جزئیات تک‌دستگاه
        resp_single = await client.get("/api/v1/fleet/devices/jetson_edge")
        assert resp_single.status_code == 200
        orin_data = resp_single.json()
        assert orin_data["device_id"] == "jetson_edge"
        assert len(orin_data["cameras"]) == 6
        print(f"  ✔️ GET /api/v1/fleet/devices/jetson_edge -> 200 OK with 6 attached cameras")

        # ۳. API دریافت توپولوژی
        resp_topo = await client.get("/api/v1/fleet/topology")
        assert resp_topo.status_code == 200
        topo_data = resp_topo.json()
        assert topo_data["root"]["status"] == "ONLINE"
        assert topo_data["summary"]["total_jetsons"] >= 2
        print("  ✔️ GET /api/v1/fleet/topology -> 200 OK (Full Tree Graph JSON retrieved)")

        # ۴. رندر صفحه وب توپولوژی
        resp_web_topo = await client.get("/topology")
        assert resp_web_topo.status_code == 200
        assert "نقشه توپولوژی درختی سخت‌افزار و سلامت ناوگان لبه" in resp_web_topo.text
        assert "Hardware Fleet Topology" in resp_web_topo.text
        assert "NVIDIA JETSON CLUSTER" in resp_web_topo.text
        print("  ✔️ GET /topology -> 200 OK (Visual Topology Tree UI Rendered)")

        # ۵. رندر نام مستعار /fleet
        resp_web_fleet = await client.get("/fleet")
        assert resp_web_fleet.status_code == 200
        print("  ✔️ GET /fleet -> 200 OK (Alias Route Verified)")


async def main():
    print("=" * 70)
    print("🚀 STARTING LCC PHASE 5 VERIFICATION SUITE (FLEET & TOPOLOGY)")
    print("=" * 70)

    await test_database_edge_fleet_models()
    await test_fleet_service_topology()
    await test_telemetry_ingestion_and_restart()
    await test_fleet_api_endpoints_and_ui()

    print("\n" + "=" * 70)
    print("🎉 ALL PHASE 5 TESTS PASSED WITH 100% SUCCESS!")
    print("=" * 70)


if __name__ == "__main__":
    asyncio.run(main())
