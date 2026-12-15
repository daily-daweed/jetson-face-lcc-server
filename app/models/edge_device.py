"""
edge_device.py - مدل سخت‌افزاری بردهای انویدیا جتسون در شبکه نظارتی LCC
"""

from datetime import datetime, timezone
from sqlalchemy import Column, String, Float, Integer, DateTime, Boolean
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class EdgeDevice(BaseModel):
    __tablename__ = "edge_devices"

    device_id = Column(String(64), unique=True, index=True, nullable=False)  # e.g., "jetson_orin_master"
    name = Column(String(128), nullable=False)                                # e.g., "Jetson AGX Orin (رک مرکزی)"
    model_type = Column(String(64), default="Jetson AGX Orin 64GB", nullable=False)
    ip_address = Column(String(64), nullable=False)                          # e.g., "192.168.1.120"
    mac_address = Column(String(32), nullable=True)
    status = Column(String(16), default="ONLINE", nullable=False)            # ONLINE, DEGRADED, OFFLINE
    is_active = Column(Boolean, default=True, nullable=False)
    last_heartbeat = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    # Hardware Telemetry
    gpu_temp = Column(Float, default=42.0)                                   # Celsius
    gpu_usage_pct = Column(Float, default=58.0)                              # 0-100%
    cpu_temp = Column(Float, default=45.0)                                   # Celsius
    cpu_usage_pct = Column(Float, default=34.0)                              # 0-100%
    ram_usage_mb = Column(Integer, default=4120)                             # MB
    ram_total_mb = Column(Integer, default=32768)                            # MB
    power_watts = Column(Float, default=24.5)                                # Watts
    deepstream_fps = Column(Float, default=119.8)                            # Cumulative pipeline FPS
    firmware_version = Column(String(64), default="JetPack 6.0 (L4T 36.3.0)")
    description = Column(String(255), nullable=True)

    # Relationships: One Jetson hosts many Cameras
    cameras = relationship("Camera", back_populates="edge_device", lazy="selectin")

    def __repr__(self):
        return f"<EdgeDevice {self.device_id}: {self.name} [{self.status}] GPU:{self.gpu_temp}°C>"

