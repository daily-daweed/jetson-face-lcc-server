"""
rule_engine.py - موتور ارزیابی قوانین امنیتی و صدور هشدارهای نظارتی بر اساس دیتابیس
"""

import json
import logging
from datetime import datetime, time
from typing import Optional, List, Dict, Any

from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.event import Event
from lcc_server.app.models.person import Person
from lcc_server.app.models.rule import Rule
from lcc_server.app.models.watchlist import Watchlist

logger = logging.getLogger("lcc.rule_engine")


class RuleEngine:
    @classmethod
    async def evaluate_event(cls, session: AsyncSession, event: Event) -> List[Alarm]:
        """
        ارزیابی بلادرنگ رویداد تردد ورودی در برابر تمامی قوانین فعال تعریف‌شده در پایگاه داده
        """
        triggered_alarms: List[Alarm] = []

        # ۱. واکشی تمامی قوانین فعال از دیتابیس
        stmt = select(Rule).where(Rule.is_active == True)
        res = await session.execute(stmt)
        active_rules = res.scalars().all()
        if not active_rules:
            return triggered_alarms

        rule_map = {r.rule_type: r for r in active_rules}

        # دریافت مشخصات فرد و لیست نظارتی در صورت شناسایی
        person: Optional[Person] = None
        watchlist: Optional[Watchlist] = None
        if event.person_id:
            p_res = await session.execute(select(Person).where(Person.id == event.person_id))
            person = p_res.scalar_one_or_none()
            if person and person.watchlist_id:
                wl_res = await session.execute(select(Watchlist).where(Watchlist.id == person.watchlist_id))
                watchlist = wl_res.scalar_one_or_none()

        # ----------------------------------------------------------------------
        # ----------------------------------------------------------------------
        # قانون ۱: هشدار ورود افراد لیست سیاه (BLACKLIST)
        # ----------------------------------------------------------------------
        if "BLACKLIST" in rule_map:
            rule = rule_map["BLACKLIST"]
            is_blacklisted = False
            if watchlist and watchlist.code == "BLACKLIST":
                is_blacklisted = True
            elif person and person.person_code and person.person_code.upper().startswith("BLK-"):
                is_blacklisted = True
            elif event.recognition_status == "BLACKLIST":
                is_blacklisted = True
            elif person and ("لیست سیاه" in (person.notes or "") or "ممنوع" in (person.job_title or "")):
                is_blacklisted = True

            if is_blacklisted:
                p_name = person.full_name if person else (event.person_name or "سوژه تحت نظر")
                alarm = Alarm(
                    event_id=event.id,
                    rule_id=rule.id,
                    rule=rule,
                    severity=rule.severity or "CRITICAL",
                    status="UNREAD",
                    message=f"🚨 هشدار بحرانی: حضور فرد لیست سیاه امنیتی ({p_name}) در {event.camera_code}"
                )
                setattr(alarm, "_rule_type", "BLACKLIST")
                session.add(alarm)
                triggered_alarms.append(alarm)

        # ----------------------------------------------------------------------
        # قانون ۲: هشدار تلاش برای جعل هویت با عکس/صفحه نمایش (SPOOF)
        # ----------------------------------------------------------------------
        if "SPOOF" in rule_map:
            rule = rule_map["SPOOF"]
            params = {}
            try:
                params = json.loads(rule.parameters_json or "{}")
            except Exception:
                pass
            threshold = float(params.get("threshold", 0.70))

            if (event.spoof_score is not None and event.spoof_score >= threshold) or event.recognition_status == "SPOOF":
                alarm = Alarm(
                    event_id=event.id,
                    rule_id=rule.id,
                    rule=rule,
                    severity=rule.severity or "WARNING",
                    status="UNREAD",
                    message=f"هشدار تقلب: مشکوک به تلاش برای جعل هویت بیومتریک در {event.camera_code} (امتیاز ریسک: {event.spoof_score:.2f})"
                )
                setattr(alarm, "_rule_type", "SPOOF")
                session.add(alarm)
                triggered_alarms.append(alarm)

        # ----------------------------------------------------------------------
        # قانون ۳: هشدار چهره پوشانده شده یا ماسک‌زده (COVERED_FACE)
        # ----------------------------------------------------------------------
        if "COVERED_FACE" in rule_map:
            rule = rule_map["COVERED_FACE"]
            if event.recognition_status == "COVERED":
                alarm = Alarm(
                    event_id=event.id,
                    rule_id=rule.id,
                    rule=rule,
                    severity=rule.severity or "WARNING",
                    status="UNREAD",
                    message=f"هشدار امنیتی: تشخیص چهره پوشانده‌شده یا ماسک‌زده در {event.camera_code}"
                )
                setattr(alarm, "_rule_type", "COVERED_FACE")
                session.add(alarm)
                triggered_alarms.append(alarm)

        # ----------------------------------------------------------------------
        # قانون ۴: هشدار تردد در زون غیرمجاز (RESTRICTED_ZONE)
        # ----------------------------------------------------------------------
        if "RESTRICTED_ZONE" in rule_map:
            rule = rule_map["RESTRICTED_ZONE"]
            params = {}
            try:
                params = json.loads(rule.parameters_json or "{}")
            except Exception:
                pass

            restricted_cams = [c.strip().lower() for c in params.get("restricted_cameras", ["cam_2"])]
            default_allow = bool(params.get("allow_personnel", True))
            default_wls = [str(w).strip().upper() for w in params.get("allowed_watchlists", ["STAFF", "VIP"]) if str(w).strip()]
            raw_policies = params.get("camera_policies") or {}
            camera_policies = {
                str(k).strip().lower(): v
                for k, v in raw_policies.items()
                if isinstance(v, dict)
            }

            ev_cam = (event.camera_code or "").strip().lower()
            if ev_cam in restricted_cams:
                cam_policy = camera_policies.get(ev_cam, {})
                allow_personnel = bool(cam_policy.get("allow_personnel", default_allow))
                raw_cam_wls = cam_policy.get("allowed_watchlists", default_wls)
                allowed_wls = [str(w).strip().upper() for w in raw_cam_wls if str(w).strip()]

                is_violation = False
                target_name = person.full_name if person else (event.person_name if event.person_name and event.person_name not in ("ناشناس", "Unknown") else "انسان / فرد ناشناس")
                reason = ""

                if not allow_personnel:
                    # ممنوعیت مطلق: ورود هر انسانی به این دوربین فوراً تخلف بحرانی است (بدون نیاز به ریکوگنیشن)
                    is_violation = True
                    reason = f"ورود غیرمجاز به زون کاملاً ممنوعه ({target_name})"
                else:
                    # تردد فقط برای دسته‌های مجاز تعریف‌شده مجاز است؛ ورود افراد ناشناس، بدون مجوز یا لیست سیاه تخلف است
                    wl_code = watchlist.code.upper() if watchlist and watchlist.code else ""
                    if wl_code == "BLACKLIST":
                        is_violation = True
                        reason = f"ورود فرد لیست سیاه به محوطه اختصاصی ({target_name})"
                    elif not person or event.recognition_status != "KNOWN":
                        is_violation = True
                        reason = f"ورود فرد ناشناس / غیرپرسنل به محوطه حساس ({target_name})"
                    elif not wl_code or wl_code not in allowed_wls:
                        is_violation = True
                        reason = f"ورود فرد فاقد مجوز دسترسی به زون اختصاصی ({target_name})"

                if is_violation:
                    alarm = Alarm(
                        event_id=event.id,
                        rule_id=rule.id,
                        rule=rule,
                        severity=rule.severity or "CRITICAL",
                        status="UNREAD",
                        message=f"⛔ هشدار زون غیرمجاز: {reason} در دوربین {event.camera_code}"
                    )
                    setattr(alarm, "_rule_type", "RESTRICTED_ZONE")
                    session.add(alarm)
                    triggered_alarms.append(alarm)

        # ----------------------------------------------------------------------
        # قانون ۵: هشدار تردد خارج از ساعت اداری (AFTER_HOURS)
        # ----------------------------------------------------------------------
        if "AFTER_HOURS" in rule_map:
            rule = rule_map["AFTER_HOURS"]
            params = {}
            try:
                params = json.loads(rule.parameters_json or "{}")
            except Exception:
                pass

            start_str = str(params.get("start", "20:00")).strip()
            end_str = str(params.get("end", "06:00")).strip()
            try:
                start_t = datetime.strptime(start_str, "%H:%M").time()
                end_t = datetime.strptime(end_str, "%H:%M").time()
                ev_dt = event.timestamp or datetime.now()
                if ev_dt.tzinfo is not None:
                    ev_dt = ev_dt.astimezone()
                cur_t = ev_dt.time()

                in_after_hours = (
                    (cur_t >= start_t or cur_t <= end_t)
                    if start_t > end_t
                    else (start_t <= cur_t <= end_t)
                )
                if in_after_hours:
                    p_name = person.full_name if person else (event.person_name or "فرد ناشناس")
                    alarm = Alarm(
                        event_id=event.id,
                        rule_id=rule.id,
                        rule=rule,
                        severity=rule.severity or "WARNING",
                        status="UNREAD",
                        message=f"هشدار تردد خارج از ساعت اداری: حضور {p_name} در دوربین {event.camera_code} (ساعت {cur_t.strftime('%H:%M')})"
                    )
                    setattr(alarm, "_rule_type", "AFTER_HOURS")
                    session.add(alarm)
                    triggered_alarms.append(alarm)
            except Exception as e:
                logger.warning(f"Invalid AFTER_HOURS parameters ({start_str}-{end_str}): {e}")

        # ----------------------------------------------------------------------
        # قانون ۶: هشدار توقف طولانی و پرسه زدن (LOITERING)
        # ----------------------------------------------------------------------
        if "LOITERING" in rule_map:
            rule = rule_map["LOITERING"]
            params = {}
            try:
                params = json.loads(rule.parameters_json or "{}")
            except Exception:
                pass
            try:
                max_seconds = float(params.get("max_seconds", 30))
            except (TypeError, ValueError):
                max_seconds = 30.0

            if event.dwell_seconds is not None and event.dwell_seconds >= max_seconds:
                p_name = person.full_name if person else (event.person_name or "فرد ناشناس")
                alarm = Alarm(
                    event_id=event.id,
                    rule_id=rule.id,
                    rule=rule,
                    severity=rule.severity or "INFO",
                    status="UNREAD",
                    message=f"هشدار پرسه و توقف طولانی: حضور {p_name} به مدت {int(event.dwell_seconds)} ثانیه در دوربین {event.camera_code}"
                )
                setattr(alarm, "_rule_type", "LOITERING")
                session.add(alarm)
                triggered_alarms.append(alarm)

        return triggered_alarms


rule_engine = RuleEngine()
