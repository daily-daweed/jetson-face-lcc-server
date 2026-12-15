from sqlalchemy import Column, String, Integer, Text, DateTime
from lcc_server.app.models.base import BaseModel


class PendingEdgeSync(BaseModel):
    """صف ماندگار عملیات همگام‌سازی گالری هنگام آفلاین بودن نود جتسون"""

    __tablename__ = "pending_edge_sync"

    op_type = Column(String(32), nullable=False, index=True)  # UPSERT_PERSON | REMOVE_PERSON | RENAME_TOKEN
    identity_token = Column(String(128), nullable=False, index=True)
    person_code = Column(String(64), nullable=True, index=True)
    payload_json = Column(Text, nullable=False)
    status = Column(String(16), default="PENDING", nullable=False, index=True)  # PENDING | DONE
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(Text, nullable=True)
    synced_at = Column(DateTime, nullable=True)
