from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Text
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Alarm(BaseModel):
    __tablename__ = "alarms"
    
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), index=True, nullable=False)
    rule_id = Column(Integer, ForeignKey("rules.id", ondelete="SET NULL"), index=True, nullable=True)
    
    severity = Column(String(16), default="WARNING", index=True, nullable=False)  # INFO, WARNING, CRITICAL
    status = Column(String(16), default="UNREAD", index=True, nullable=False)      # UNREAD, ACKNOWLEDGED, RESOLVED
    message = Column(String(255), nullable=False)
    
    acknowledged_at = Column(DateTime, nullable=True)
    acknowledged_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    notes = Column(Text, nullable=True)
    
    # Relationships
    event = relationship("Event", back_populates="alarms")
    rule = relationship("Rule", back_populates="alarms")
    acknowledged_by = relationship("User", foreign_keys=[acknowledged_by_user_id])
    
    def __repr__(self):
        return f"<Alarm id={self.id} severity={self.severity} status={self.status}: {self.message}>"

