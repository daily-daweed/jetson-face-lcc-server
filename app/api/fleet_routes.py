"""
fleet_routes.py - اندپوینت‌های مدیریت ناوگان سخت‌افزاری، توپولوژی درختی و تله‌متری جتسون‌ها
"""

from typing import Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from lcc_server.app.core.database import get_db
from lcc_server.app.models.edge_device import EdgeDevice
from lcc_server.app.services.fleet_service import fleet_service
from lcc_server.app.services.edge_sync_service import edge_sync_service

router = APIRouter(prefix="/api/v1/fleet", tags=["Fleet & Topology Management"])


@router.get("/topology")
async def get_fleet_topology(db: AsyncSession = Depends(get_db)):
    """دریافت گراف کامل توپولوژی درختی: سرور مرکزی -> جتسون‌ها -> دوربین‌ها"""
    return await fleet_service.get_topology_tree(db)


@router.get("/devices")
async def list_fleet_devices(db: AsyncSession = Depends(get_db)):
    """دریافت لیست کلیه بردهای جتسون متصل به سامانه"""
    stmt = (
        select(EdgeDevice)
        .options(selectinload(EdgeDevice.cameras))
        .order_by(EdgeDevice.id)
    )
    res = await db.execute(stmt)
    devices = res.scalars().all()
    return [
        {
            "id": dev.id,
            "device_id": dev.device_id,
            "name": dev.name,
            "model_type": dev.model_type,
            "ip_address": dev.ip_address,
            "mac_address": dev.mac_address,
            "status": dev.status,
            "gpu_temp": dev.gpu_temp,
            "gpu_usage_pct": dev.gpu_usage_pct,
            "cpu_temp": dev.cpu_temp,
            "ram_usage_mb": dev.ram_usage_mb,
            "ram_total_mb": dev.ram_total_mb,
            "power_watts": dev.power_watts,
            "deepstream_fps": dev.deepstream_fps,
            "firmware_version": dev.firmware_version,
            "cameras_count": len(dev.cameras),
            "last_heartbeat": dev.last_heartbeat.isoformat() if dev.last_heartbeat else None
        }
        for dev in devices
    ]


@router.get("/devices/{device_id}")
async def get_fleet_device(device_id: str, db: AsyncSession = Depends(get_db)):
    """دریافت جزئیات و تله‌متری زنده یک نود سخت‌افزاری جتسون"""
    stmt = (
        select(EdgeDevice)
        .options(selectinload(EdgeDevice.cameras))
        .where(EdgeDevice.device_id == device_id)
    )
    res = await db.execute(stmt)
    device = res.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="دستگاه جتسون مورد نظر یافت نشد.")

    return {
        "id": device.id,
        "device_id": device.device_id,
        "name": device.name,
        "model_type": device.model_type,
        "ip_address": device.ip_address,
        "mac_address": device.mac_address,
        "status": device.status,
        "gpu_temp": device.gpu_temp,
        "gpu_usage_pct": device.gpu_usage_pct,
        "cpu_temp": device.cpu_temp,
        "cpu_usage_pct": device.cpu_usage_pct,
        "ram_usage_mb": device.ram_usage_mb,
        "ram_total_mb": device.ram_total_mb,
        "power_watts": device.power_watts,
        "deepstream_fps": device.deepstream_fps,
        "firmware_version": device.firmware_version,
        "last_heartbeat": device.last_heartbeat.isoformat() if device.last_heartbeat else None,
        "cameras": [
            {
                "camera_code": c.camera_code,
                "name": c.name,
                "location": c.location,
                "status": c.status,
                "fps": c.fps,
                "resolution": c.resolution,
                "bitrate_kbps": c.bitrate_kbps,
                "codec": c.codec,
            }
            for c in device.cameras
        ]
    }


@router.get("/storage-stats")
async def get_storage_stats():
    """دریافت آمار مصرف حافظه دیسک سرور LCC و تفکیک دیتابیس و عکس‌ها"""
    return fleet_service.get_storage_stats()


@router.post("/devices/{device_id}/telemetry")
async def ingest_device_telemetry(
    device_id: str,
    payload: Dict[str, Any],
    db: AsyncSession = Depends(get_db)
):
    """ثبت بسته تله‌متری ارسالی از سمت جتسون (دما، حافظه، فریم‌ریت، توان)"""
    device = await fleet_service.update_device_telemetry(db, device_id, payload)
    flush_res = {"flushed": 0}
    try:
        if await edge_sync_service.count_pending_sync(db) > 0:
            flush_res = await edge_sync_service.flush_pending_sync(db)
            await db.commit()
    except Exception:
        pass
    return {
        "success": True,
        "device_id": device.device_id,
        "status": device.status,
        "flushed_pending_sync": flush_res.get("flushed", 0),
        "timestamp": device.last_heartbeat.isoformat()
    }


@router.post("/devices/{device_id}/restart")
async def restart_edge_pipeline(
    device_id: str,
    db: AsyncSession = Depends(get_db)
):
    """ارسال فرمان راه‌اندازی مجدد پایپ‌لاین هوش مصنوعی DeepStream روی برد جتسون"""
    return await fleet_service.restart_pipeline(db, device_id)

