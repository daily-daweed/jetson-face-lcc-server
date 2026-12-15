from sqlalchemy import Column, String, Integer, DateTime, LargeBinary, Boolean
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class AnonymousCluster(BaseModel):
    __tablename__ = "anonymous_clusters"
    
    cluster_id = Column(String(64), unique=True, index=True, nullable=False)  # e.g., "UNK_20261113_001"
    representative_avatar_path = Column(String(255), nullable=True)
    representative_vector = Column(LargeBinary, nullable=True)  # 512 float32 = 2048 bytes
    
    first_seen_cam = Column(String(32), nullable=True)
    first_seen_time = Column(DateTime, nullable=True)
    
    last_seen_cam = Column(String(32), nullable=True)
    last_seen_time = Column(DateTime, nullable=True, index=True)
    
    sighting_count = Column(Integer, default=1, nullable=False)
    is_identified = Column(Boolean, default=False, nullable=False)
    converted_person_id = Column(Integer, nullable=True)
    
    # Relationships
    events = relationship("Event", back_populates="anonymous_cluster", lazy="selectin")
    
    def __repr__(self):
        return f"<AnonymousCluster {self.cluster_id} sightings={self.sighting_count}>"

