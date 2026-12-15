from sqlalchemy import Column, String, Boolean, DateTime, Float, Integer, ForeignKey
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Camera(BaseModel):
    __tablename__ = "cameras"
    
    camera_code = Column(String(32), unique=True, index=True, nullable=False)  # e.g., "cam_0"
    name = Column(String(128), nullable=False)                                # e.g., "ورودی اصلی"
    stream_url = Column(String(255), nullable=True)                           # RTSP or MJPEG URL
    location = Column(String(128), nullable=True)                             # e.g., "طبقه همکف - گیت ۱"
    status = Column(String(16), default="OFFLINE", nullable=False)            # ONLINE, OFFLINE, ERROR
    is_active = Column(Boolean, default=True, nullable=False)
    last_heartbeat = Column(DateTime, nullable=True)

    # Technical Stream & Telemetry Specs
    fps = Column(Float, default=30.0)                                         # Real-time frame rate
    resolution = Column(String(32), default="1920x1080")                      # Resolution string
    bitrate_kbps = Column(Integer, default=4096)                              # Stream bitrate
    codec = Column(String(32), default="H.264 / NVDEC")                       # Video decoder pipeline

    # Foreign Key linking to parent Jetson EdgeDevice
    edge_device_id = Column(Integer, ForeignKey("edge_devices.id", ondelete="SET NULL"), nullable=True)
    
    # Relationships
    edge_device = relationship("EdgeDevice", back_populates="cameras", lazy="selectin")
    events = relationship("Event", back_populates="camera", lazy="selectin")
    
    def __repr__(self):
        return f"<Camera {self.camera_code}: {self.name} [{self.status}] @ {self.fps}FPS>"

