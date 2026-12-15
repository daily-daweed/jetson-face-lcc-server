from sqlalchemy import (
    Column, Integer, String, Float, DateTime, LargeBinary, ForeignKey, Text, Index
)
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Event(BaseModel):
    __tablename__ = "events"
    
    timestamp = Column(DateTime, index=True, nullable=False)
    camera_id = Column(Integer, ForeignKey("cameras.id"), index=True, nullable=False)
    camera_code = Column(String(32), index=True, nullable=False)  # e.g., "cam_0"
    
    recognition_status = Column(String(16), index=True, nullable=False)  # KNOWN, UNKNOWN, SPOOF, COVERED
    person_id = Column(Integer, ForeignKey("persons.id", ondelete="SET NULL"), nullable=True, index=True)
    person_name = Column(String(128), nullable=True, index=True)
    anonymous_cluster_id = Column(Integer, ForeignKey("anonymous_clusters.id", ondelete="SET NULL"), nullable=True, index=True)
    
    confidence = Column(Float, default=0.0, nullable=False)
    quality_score = Column(Float, default=0.0, nullable=False)
    spoof_score = Column(Float, default=0.0, nullable=False)
    track_id = Column(Integer, default=0, nullable=False)
    bbox = Column(String(64), nullable=True)  # "left,top,width,height"
    snapshot_path = Column(String(255), nullable=True)  # Relative to storage/snaps/YYYY/MM/DD/uuid.jpg
    embedding_vector = Column(LargeBinary, nullable=True)  # 512 float32 = 2048 bytes
    dwell_seconds = Column(Float, default=0.0, nullable=False)
    raw_metadata = Column(Text, nullable=True)
    
    # Relationships
    camera = relationship("Camera", back_populates="events")
    person = relationship("Person", back_populates="events")
    anonymous_cluster = relationship("AnonymousCluster", back_populates="events")
    alarms = relationship("Alarm", back_populates="event", cascade="all, delete-orphan", lazy="selectin")
    
    # Composite B-Tree indexes for scaling to millions of records
    __table_args__ = (
        Index("idx_events_time_cam", timestamp.desc(), camera_code),
        Index("idx_events_status_time", recognition_status, timestamp.desc()),
        Index("idx_events_person_time", person_id, timestamp.desc()),
    )
    
    def __repr__(self):
        return f"<Event id={self.id} cam={self.camera_code} status={self.recognition_status} name={self.person_name}>"

