"""
rule_routes.py - اندپوینت‌های مدیریت و پیکربندی قوانین امنیتی و هشدارها
"""

import json
from typing import Optional, List, Dict, Any
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.core.database import get_db
from lcc_server.app.models.rule import Rule

router = APIRouter(prefix="/api/v1/rules", tags=["Security Rules"])


class RuleUpdateSchema(BaseModel):
    is_active: Optional[bool] = None
    severity: Optional[str] = None
    parameters_json: Optional[str] = None


@router.get("")
async def list_rules(db: AsyncSession = Depends(get_db)):
    """فهرست کلیه قوانین امنیتی سامانه به همراه وضعیت فعال/غیرفعال و آستانه‌ها"""
    stmt = select(Rule).order_by(Rule.id)
    res = await db.execute(stmt)
    rules = res.scalars().all()

    return [
        {
            "id": r.id,
            "name": r.name,
            "rule_type": r.rule_type,
            "severity": r.severity,
            "is_active": r.is_active,
            "parameters": json.loads(r.parameters_json or "{}")
        }
        for r in rules
    ]


@router.put("/{rule_id}")
async def update_rule(rule_id: int, payload: RuleUpdateSchema, db: AsyncSession = Depends(get_db)):
    """به‌روزرسانی تنظیمات یا فعال/غیرفعال‌سازی یک قانون امنیتی"""
    stmt = select(Rule).where(Rule.id == rule_id)
    res = await db.execute(stmt)
    rule = res.scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="قانون امنیتی مورد نظر یافت نشد.")

    if payload.is_active is not None:
        rule.is_active = payload.is_active
    if payload.severity is not None:
        rule.severity = payload.severity.upper()
    if payload.parameters_json is not None:
        rule.parameters_json = payload.parameters_json

    db.add(rule)
    await db.commit()
    await db.refresh(rule)

    return {
        "status": "success",
        "message": f"قانون '{rule.name}' با موفقیت به‌روزرسانی شد.",
        "rule": {
            "id": rule.id,
            "name": rule.name,
            "rule_type": rule.rule_type,
            "severity": rule.severity,
            "is_active": rule.is_active,
            "parameters": json.loads(rule.parameters_json or "{}")
        }
    }

