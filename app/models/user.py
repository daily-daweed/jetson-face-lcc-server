from sqlalchemy import Column, String, Boolean, DateTime
from lcc_server.app.models.base import BaseModel


class User(BaseModel):
    __tablename__ = "users"
    
    username = Column(String(64), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(128), nullable=False)
    role = Column(String(32), default="OPERATOR", nullable=False)  # ADMIN, SUPERVISOR, OPERATOR, VIEWER
    is_active = Column(Boolean, default=True, nullable=False)
    last_login_at = Column(DateTime, nullable=True)
    
    def __repr__(self):
        return f"<User {self.username} ({self.role})>"

