from datetime import datetime
from sqlalchemy import Column, String, Integer, Float, Boolean, DateTime, LargeBinary, ForeignKey, Text
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Person(BaseModel):
    __tablename__ = "persons"
    
    person_code = Column(String(64), unique=True, index=True, nullable=False)  # Directory/gallery ID
    full_name = Column(String(128), index=True, nullable=False)
    department = Column(String(128), nullable=True)
    job_title = Column(String(128), nullable=True)
    phone = Column(String(32), nullable=True)
    watchlist_id = Column(Integer, ForeignKey("watchlists.id"), nullable=True)
    avatar_path = Column(String(255), nullable=True)  # Relative path to storage/gallery/{person_code}/profile.jpg
    notes = Column(Text, nullable=True)
    
    # Real-time tracking status
    last_seen_cam = Column(String(32), nullable=True)
    last_seen_time = Column(DateTime, nullable=True, index=True)
    last_seen_confidence = Column(Float, default=0.0)
    total_sightings = Column(Integer, default=0)
    is_active = Column(Boolean, default=True, nullable=False)
    
    # Relationships
    watchlist = relationship("Watchlist", back_populates="persons", lazy="selectin")
    embeddings = relationship("PersonEmbedding", back_populates="person", cascade="all, delete-orphan", lazy="selectin")
    events = relationship("Event", back_populates="person", lazy="selectin")
    
    def __repr__(self):
        return f"<Person {self.person_code}: {self.full_name}>"


class PersonEmbedding(BaseModel):
    __tablename__ = "person_embeddings"
    
    person_id = Column(Integer, ForeignKey("persons.id", ondelete="CASCADE"), nullable=False, index=True)
    embedding_vector = Column(LargeBinary, nullable=False)  # 512 float32 = 2048 bytes
    photo_path = Column(String(255), nullable=True)
    quality_score = Column(Float, default=0.0)
    
    # Relationships
    person = relationship("Person", back_populates="embeddings")
    
    def __repr__(self):
        return f"<PersonEmbedding person_id={self.person_id} quality={self.quality_score:.2f}>"

