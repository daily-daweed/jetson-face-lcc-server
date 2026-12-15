from sqlalchemy import Column, String, Boolean, Text
from sqlalchemy.orm import relationship
from lcc_server.app.models.base import BaseModel


class Rule(BaseModel):
    __tablename__ = "rules"
    
    name = Column(String(128), nullable=False)
    # Rule types: BLACKLIST, AFTER_HOURS, LOITERING, CROWD_DENSITY, COVERED_FACE, SPOOF
    rule_type = Column(String(32), index=True, nullable=False)
    parameters_json = Column(Text, default="{}", nullable=False)
    severity = Column(String(16), default="WARNING", nullable=False)  # INFO, WARNING, CRITICAL
    is_active = Column(Boolean, default=True, nullable=False)
    
    # Relationships
    alarms = relationship("Alarm", back_populates="rule", lazy="selectin")
    
    def __repr__(self):
        return f"<Rule {self.name} ({self.rule_type}) [{self.severity}]>"

