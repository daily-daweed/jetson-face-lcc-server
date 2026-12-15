from sqlalchemy import Column, String, Integer
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Watchlist(BaseModel):
    __tablename__ = "watchlists"
    
    code = Column(String(32), unique=True, index=True, nullable=False)  # BLACKLIST, VIP, STAFF, CONTRACTOR, GUEST
    name = Column(String(64), nullable=False)                          # e.g., "لیست سیاه", "پرسنل رسمی"
    color_hex = Column(String(16), default="#3b82f6", nullable=False)  # UI tag color
    severity_level = Column(Integer, default=0, nullable=False)        # 0: Normal, 1: Notice, 2: Warning, 3: Critical
    description = Column(String(255), nullable=True)
    
    # Relationships
    persons = relationship("Person", back_populates="watchlist", lazy="selectin")
    
    def __repr__(self):
        return f"<Watchlist {self.code}: {self.name}>"

