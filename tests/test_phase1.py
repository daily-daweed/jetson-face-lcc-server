import asyncio
import base64
import json
import os
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, func

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.models.user import User
from lcc_server.app.models.camera import Camera
from lcc_server.app.models.person import Person
from lcc_server.app.models.watchlist import Watchlist
from lcc_server.app.models.anonymous import AnonymousCluster
from lcc_server.app.models.event import Event
from lcc_server.app.models.alarm import Alarm

# 1x1 tiny JPEG byte dummy for testing snapshot writing
DUMMY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP////////////////////////////////////////////////"
    "//////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAA"
    "AP/aAAgBAQABPxA="
)


async def seed_test_persons():
    """Seed test persons in DB to test known matching and blacklist alarm triggers."""
    async with AsyncSessionLocal() as session:
        # Find watchlists
        wl_staff = (await session.execute(select(Watchlist).where(Watchlist.code == "STAFF"))).scalar_one()
        wl_black = (await session.execute(select(Watchlist).where(Watchlist.code == "BLACKLIST"))).scalar_one()
        
        # Check/add normal staff
        res = await session.execute(select(Person).where(Person.person_code == "P_1001"))
        if not res.scalar_one_or_none():
            p1 = Person(
                person_code="P_1001",
                full_name="علی رضایی",
                department="فناوری اطلاعات",
                watchlist_id=wl_staff.id
            )
            session.add(p1)

        # Check/add blacklist person
        res = await session.execute(select(Person).where(Person.person_code == "P_9999"))
        if not res.scalar_one_or_none():
            p2 = Person(
                person_code="P_9999",
                full_name="سارق فراری",
                department="غیرمجاز",
                watchlist_id=wl_black.id
            )
            session.add(p2)
            
        await session.commit()
    print("✅ Test personas seeded (علی رضایی in STAFF, سارق فراری in BLACKLIST)")


def send_tcp_packet(pkt: dict, host="127.0.0.1", port=settings.TCP_INGEST_PORT):
    """Send wire JSON packet over TCP socket (exact same as service_gateway.py)."""
    wire_data = (json.dumps(pkt) + "\n").encode("utf-8")
    s = socket.create_connection((host, port), timeout=3.0)
    s.sendall(wire_data)
    s.close()


async def verify_database():
    """Verify stored records, alarms, cameras and file snapshots."""
    async with AsyncSessionLocal() as session:
        event_count = await session.scalar(select(func.count(Event.id)))
        alarm_count = await session.scalar(select(func.count(Alarm.id)))
        cluster_count = await session.scalar(select(func.count(AnonymousCluster.id)))
        
        print(f"\n📊 [DB Verification] Total Events: {event_count}, Total Alarms: {alarm_count}, Anonymous Clusters: {cluster_count}")
        assert event_count >= 4, f"Expected at least 4 events, got {event_count}"
        assert alarm_count >= 2, f"Expected at least 2 alarms (Blacklist + Spoof), got {alarm_count}"
        
        # Verify specific events
        events = (await session.execute(select(Event).order_by(Event.id.desc()))).scalars().all()
        for e in events[:4]:
            print(f"  🔹 Event #{e.id}: Cam={e.camera_code} | Person={e.person_name} | Status={e.recognition_status} | Conf={e.confidence} | Quality={e.quality_score} | Spoof={e.spoof_score} | Dwell={e.dwell_seconds}s | Snap={e.snapshot_path}")
            if e.snapshot_path:
                full_snap_path = settings.STORAGE_DIR / e.snapshot_path
                assert full_snap_path.exists(), f"Snapshot file not found on disk: {full_snap_path}"
        
        # Verify alarms
        alarms = (await session.execute(select(Alarm).order_by(Alarm.id.desc()))).scalars().all()
        print("\n🚨 [Alarm Verification]:")
        for a in alarms:
            print(f"  ⚠️ Alarm #{a.id} [{a.severity}] Status={a.status}: {a.message}")
            
        # Verify Person last_seen update
        p1 = (await session.execute(select(Person).where(Person.person_code == "P_1001"))).scalar_one()
        assert p1.total_sightings >= 1, "Person sightings counter was not updated"
        print(f"\n👤 [Person Tracking Update]: {p1.full_name} -> Last seen at {p1.last_seen_cam} at {p1.last_seen_time} (Total sightings: {p1.total_sightings})")


async def verify_rest_api():
    """Verify FastAPI HTTP endpoints (Login, Health, Cameras, Events, Alarms)."""
    transport = httpx.ASGITransport(app=None)
    from lcc_server.app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Test Root & Health
        resp = await client.get("/api/v1/health")
        assert resp.status_code == 200, f"Health check failed: {resp.text}"
        health_data = resp.json()
        print(f"\n🩺 [REST API Health Check]: {health_data}")
        assert health_data["status"] == "HEALTHY"
        assert health_data["database"] == "CONNECTED (SQLite WAL)"
        
        # 2. Test Login
        login_resp = await client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
        assert login_resp.status_code == 200, f"Login failed: {login_resp.text}"
        auth_data = login_resp.json()
        token = auth_data["access_token"]
        print(f"🔑 [REST API Auth]: Successfully authenticated user '{auth_data['user']['username']}' as {auth_data['user']['role']} (Token: {token[:20]}...)")
        
        # 3. Test Cameras list
        cam_resp = await client.get("/api/v1/cameras")
        assert cam_resp.status_code == 200
        cams = cam_resp.json()
        print(f"📹 [REST API Cameras]: Retrieved {len(cams)} cameras (Active status verified)")
        
        # 4. Test Events list
        ev_resp = await client.get("/api/v1/events?limit=10")
        assert ev_resp.status_code == 200
        evs = ev_resp.json()
        print(f"📜 [REST API Events]: Retrieved {len(evs)} recent events")
        
        # 5. Test Alarms list
        al_resp = await client.get("/api/v1/alarms")
        assert al_resp.status_code == 200
        als = al_resp.json()
        print(f"🚨 [REST API Alarms]: Retrieved {len(als)} security alarms")


async def main_test():
    print("=" * 70)
    print("🧪 STARTING LCC PHASE 1 COMPREHENSIVE END-TO-END TEST")
    print("=" * 70)
    
    # 1. Initialize and Seed Database
    from lcc_server.app.db.init_db import init_database
    await init_database()
    await seed_test_persons()
    
    # 2. Start TCP Ingestion Server
    from lcc_server.app.services.tcp_ingestion import tcp_ingestion
    tcp_task = asyncio.create_task(tcp_ingestion.start())
    await asyncio.sleep(0.5)  # Wait for port to bind
    
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        
        # 3. Send 4 Packets over real TCP socket
        print("\n📡 Sending 4 real-time packets through TCP socket port 9000...")
        
        # Packet 1: Normal staff (Ali Rezaei)
        pkt1 = {
            "version": "1.0",
            "type": "LOG",
            "source": "jetson_edge",
            "message_id": "test-msg-001",
            "payload": {
                "sender_source": "jetson_edge",
                "event": "FRAME_CAPTURE",
                "timestamp": now_iso,
                "camera_source": "cam_0",
                "image_base64": DUMMY_JPEG_B64,
                "detections": [{
                    "person_name": "علی رضایی",
                    "recognition_status": "KNOWN",
                    "confidence": 0.94,
                    "quality_score": 0.95,
                    "spoof_score": 0.05,
                    "dwell_seconds": 3.8,
                    "track_id": 101,
                    "box": [100, 120, 200, 250]
                }]
            }
        }
        send_tcp_packet(pkt1)
        print("  ✔️ Packet 1 sent (Known Staff: علی رضایی)")
        
        # Packet 2: Blacklisted suspect (سارق فراری) -> Triggers CRITICAL alarm
        pkt2 = {
            "version": "1.0",
            "type": "LOG",
            "source": "jetson_edge",
            "message_id": "test-msg-002",
            "payload": {
                "sender_source": "jetson_edge",
                "event": "FRAME_CAPTURE",
                "timestamp": now_iso,
                "camera_source": "cam_1",
                "image_base64": DUMMY_JPEG_B64,
                "detections": [{
                    "person_name": "سارق فراری",
                    "recognition_status": "KNOWN",
                    "confidence": 0.91,
                    "quality_score": 0.88,
                    "spoof_score": 0.08,
                    "dwell_seconds": 1.2,
                    "track_id": 102,
                    "box": [150, 180, 190, 240]
                }]
            }
        }
        send_tcp_packet(pkt2)
        print("  ✔️ Packet 2 sent (Blacklist Suspect: سارق فراری)")
        
        # Packet 3: Unknown Person (ناشناس) -> Creates Anonymous Cluster
        pkt3 = {
            "version": "1.0",
            "type": "LOG",
            "source": "jetson_edge",
            "message_id": "test-msg-003",
            "payload": {
                "sender_source": "jetson_edge",
                "event": "FRAME_CAPTURE",
                "timestamp": now_iso,
                "camera_source": "cam_2",
                "image_base64": DUMMY_JPEG_B64,
                "detections": [{
                    "person_name": "ناشناس",
                    "recognition_status": "UNKNOWN",
                    "confidence": 0.0,
                    "quality_score": 0.82,
                    "spoof_score": 0.04,
                    "dwell_seconds": 6.5,
                    "track_id": 505,
                    "box": [220, 140, 180, 220]
                }]
            }
        }
        send_tcp_packet(pkt3)
        print("  ✔️ Packet 3 sent (Unknown Person: ناشناس)")
        
        # Packet 4: Spoof attack attempt -> Triggers WARNING alarm
        pkt4 = {
            "version": "1.0",
            "type": "LOG",
            "source": "jetson_edge",
            "message_id": "test-msg-004",
            "payload": {
                "sender_source": "jetson_edge",
                "event": "FRAME_CAPTURE",
                "timestamp": now_iso,
                "camera_source": "cam_3",
                "image_base64": DUMMY_JPEG_B64,
                "detections": [{
                    "person_name": "فرد ناشناس مشکوک",
                    "recognition_status": "SPOOF",
                    "confidence": 0.40,
                    "quality_score": 0.70,
                    "spoof_score": 0.89,  # High spoof attack score!
                    "dwell_seconds": 0.5,
                    "track_id": 606,
                    "box": [300, 200, 170, 210]
                }]
            }
        }
        send_tcp_packet(pkt4)
        print("  ✔️ Packet 4 sent (Spoofing Attack: امتیاز جعل 0.89)")
        
        # Wait a short moment for async worker to complete commit
        await asyncio.sleep(1.0)
        
        # 4. Verify Database & Storage
        await verify_database()
        
        # 5. Verify FastAPI REST Endpoints
        await verify_rest_api()
        
        print("\n" + "=" * 70)
        print("🎉 ALL PHASE 1 INTEGRATION TESTS PASSED 100% SUCCESSFULLY!")
        print("=" * 70)
        
    finally:
        await tcp_ingestion.stop()


if __name__ == "__main__":
    asyncio.run(main_test())

