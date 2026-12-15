import asyncio
import json
import socket
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, func

from lcc_server.app.core.config import settings
from lcc_server.app.core.database import AsyncSessionLocal
from lcc_server.app.main import app
from lcc_server.app.models.alarm import Alarm
from lcc_server.app.models.event import Event


async def test_web_routes():
    print("🧪 Testing Web Routes & Pages...")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Login Page
        resp_login = await client.get("/login")
        assert resp_login.status_code == 200
        assert "سامانه مرکزی نظارت تصویری" in resp_login.text
        print("  ✔️ GET /login -> 200 OK (Rendered properly)")

        # 2. Dashboard Page
        resp_dash = await client.get("/dashboard")
        assert resp_dash.status_code == 200
        assert "مرکز مانیتورینگ هوشمند LCC" in resp_dash.text
        assert "شخصی‌سازی نام مکان‌ها و موقعیت دوربین‌ها" in resp_dash.text
        assert "جریان ترددهای زنده" in resp_dash.text
        print("  ✔️ GET /dashboard -> 200 OK (Surveillance HUD Rendered properly)")

        # 3. KPI Stats API
        resp_stats = await client.get("/api/v1/stats/today")
        assert resp_stats.status_code == 200
        stats = resp_stats.json()
        print(f"  ✔️ GET /api/v1/stats/today -> 200 OK: {stats}")
        assert "total_events" in stats
        assert "connected_jetsons" in stats
        assert "system_status" in stats

        # 4. Camera Location Customization API (Restricted to area/location)
        resp_cam = await client.put("/api/v1/cameras/1", json={"location": "درب ورودی تشریفات VIP"})
        assert resp_cam.status_code == 200
        cam_data = resp_cam.json()
        assert cam_data["location"] == "درب ورودی تشریفات VIP"
        assert cam_data["camera_code"] == "cam_0"  # Must remain immutable
        print(f"  ✔️ PUT /api/v1/cameras/1 -> 200 OK (Location customized to: {cam_data['location']})")

        # 5. Alarm Acknowledgment API
        async with AsyncSessionLocal() as session:
            alarm = (await session.execute(select(Alarm).limit(1))).scalar_one_or_none()
            if alarm:
                resp_ack = await client.post(f"/api/v1/alarms/{alarm.id}/ack")
                assert resp_ack.status_code == 200
                print(f"  ✔️ POST /api/v1/alarms/{alarm.id}/ack -> 200 OK (Alarm Acknowledged)")


async def test_websocket_broadcast():
    print("\n🧪 Testing Real-Time WebSocket Broadcasting...")
    import websockets
    
    received_messages = []
    
    # Connect directly to the running LCC server WebSocket endpoint
    async with websockets.connect("ws://127.0.0.1:8000/ws/live") as ws:
        # Ingest a real TCP packet on port 9000
        wire_pkt = {
            "version": "1.0",
            "type": "LOG",
            "source": "jetson_edge",
            "message_id": "ws-test-msg-01",
            "payload": {
                "sender_source": "jetson_edge",
                "event": "FRAME_CAPTURE",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "camera_source": "cam_0",
                "image_base64": None,
                "detections": [{
                    "person_name": "سارق فراری",
                    "recognition_status": "KNOWN",
                    "confidence": 0.96,
                    "quality_score": 0.92,
                    "spoof_score": 0.05,
                    "dwell_seconds": 2.4,
                    "track_id": 999,
                    "box": [110, 130, 210, 260]
                }]
            }
        }
        
        # Send through TCP socket
        wire_data = (json.dumps(wire_pkt) + "\n").encode("utf-8")
        s = socket.create_connection(("127.0.0.1", settings.TCP_INGEST_PORT), timeout=3.0)
        s.sendall(wire_data)
        s.close()
        
        # Receive live broadcast over the WebSocket connection
        try:
            msg_str = await asyncio.wait_for(ws.recv(), timeout=5.0)
            msg = json.loads(msg_str)
            received_messages.append(msg)
        except asyncio.TimeoutError:
            pass
            
    assert len(received_messages) >= 1, "No WebSocket broadcast received!"
    print(f"  ✔️ Received {len(received_messages)} broadcast message(s) through WebSocket:")
    for m in received_messages:
        print(f"    📢 WS Type={m.get('type')}: {m.get('data')}")


async def main():
    print("=" * 70)
    print("🧪 STARTING LCC PHASE 2 VERIFICATION SUITE")
    print("=" * 70)
    
    # Start TCP ingestion server for the test if not already listening
    from lcc_server.app.services.tcp_ingestion import tcp_ingestion
    tcp_started_by_test = False
    try:
        await tcp_ingestion.start()
        tcp_started_by_test = True
    except OSError:
        print("  ℹ️ TCP Ingestion server already running on port 9000 (connected to running daemon).")

    try:
        await test_web_routes()
        await test_websocket_broadcast()
        print("\n" + "=" * 70)
        print("🎉 ALL PHASE 2 TESTS PASSED WITH 100% SUCCESS!")
        print("=" * 70)
    finally:
        if tcp_started_by_test:
            await tcp_ingestion.stop()


if __name__ == "__main__":
    asyncio.run(main())
