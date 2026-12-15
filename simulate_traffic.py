#!/usr/bin/env python3
"""
simulate_traffic.py - شبیه‌ساز ارسال ترافیک زنده و تست بصری وب‌داشبورد LCC
این اسکریپت چند ثانیه یک‌بار ترددهای مختلف (پرسنل مجاز، افراد ناشناس، لیست سیاه، و تلاش اسپوف)
را به پورت TCP 9000 ارسال می‌کند تا بتوانید انیمیشن و واکنش بلادرنگ وب‌داشبورد را زنده مشاهده کنید.
"""

import socket
import json
import time
import random
from datetime import datetime, timezone

import io
import base64
from PIL import Image, ImageDraw


def generate_simulated_frame(box, name, bg_hex=(15, 23, 42)):
    """Generate a realistic synthetic security camera frame with a person at coordinates `box`."""
    img = Image.new("RGB", (640, 480), color=bg_hex)
    draw = ImageDraw.Draw(img)

    # Perspective architectural lines (corridor floor & ceiling)
    draw.polygon([(0, 400), (640, 400), (640, 480), (0, 480)], fill=(30, 41, 59))
    draw.line([(0, 400), (640, 400)], fill=(51, 65, 85), width=2)
    draw.line([(0, 100), (640, 100)], fill=(30, 41, 59), width=1)

    # Ceiling lights
    for lx in (120, 320, 520):
        draw.ellipse([lx - 25, 40, lx + 25, 55], fill=(226, 232, 240))

    # Face & person body at `box`
    x1, y1 = int(box[0]), int(box[1])
    w = int(box[2] if box[2] < 300 else box[2] - box[0])
    h = int(box[3] if box[3] < 300 else box[3] - box[1])
    cx = x1 + w // 2
    cy = y1 + h // 2

    # Torso / clothing
    draw.pieslice([cx - int(w * 0.9), cy + int(h * 0.2), cx + int(w * 0.9), cy + int(h * 1.5)], 180, 360, fill=(59, 130, 246))
    # Head skin
    draw.ellipse([cx - int(w * 0.38), cy - int(h * 0.45), cx + int(w * 0.38), cy + int(h * 0.4)], fill=(229, 192, 163))
    # Hair
    draw.chord([cx - int(w * 0.38), cy - int(h * 0.52), cx + int(w * 0.38), cy - int(h * 0.1)], 180, 360, fill=(30, 25, 20))
    # Eyes
    draw.ellipse([cx - int(w * 0.18), cy - int(h * 0.1), cx - int(w * 0.08), cy - int(h * 0.02)], fill=(50, 40, 30))
    draw.ellipse([cx + int(w * 0.08), cy - int(h * 0.1), cx + int(w * 0.18), cy - int(h * 0.02)], fill=(50, 40, 30))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")

SCENARIOS = [
    {
        "cam": "cam_0",
        "name": "علی رضایی",
        "status": "KNOWN",
        "conf": 0.95,
        "quality": 0.94,
        "spoof": 0.04,
        "track": 101,
        "dwell": 3.5,
        "box": [120, 80, 200, 240]
    },
    {
        "cam": "cam_1",
        "name": "ناشناس",
        "status": "UNKNOWN",
        "conf": 0.0,
        "quality": 0.85,
        "spoof": 0.03,
        "track": 204,
        "dwell": 8.2,
        "box": [180, 110, 190, 230]
    },
    {
        "cam": "cam_2",
        "name": "مریم احمدی",
        "status": "KNOWN",
        "conf": 0.92,
        "quality": 0.96,
        "spoof": 0.02,
        "track": 305,
        "dwell": 2.1,
        "box": [140, 95, 210, 250]
    },
    {
        "cam": "cam_4",
        "name": "سارق فراری",
        "status": "KNOWN",
        "conf": 0.97,
        "quality": 0.91,
        "spoof": 0.06,
        "track": 401,
        "dwell": 1.5,
        "box": [200, 130, 180, 220]
    },
    {
        "cam": "cam_3",
        "name": "مظنون اسپوف",
        "status": "SPOOF",
        "conf": 0.45,
        "quality": 0.72,
        "spoof": 0.88,
        "track": 509,
        "dwell": 0.8,
        "box": [160, 100, 195, 235]
    }
]


def send_event(sc):
    pkt = {
        "version": "1.0",
        "type": "LOG",
        "source": "jetson_edge",
        "message_id": f"sim-{int(time.time()*1000)}",
        "payload": {
            "sender_source": "jetson_edge",
            "event": "FRAME_CAPTURE",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "camera_source": sc["cam"],
            "image_base64": generate_simulated_frame(sc["box"], sc["name"]),
            "detections": [{
                "person_name": sc["name"],
                "recognition_status": sc["status"],
                "confidence": sc["conf"],
                "quality_score": sc["quality"],
                "spoof_score": sc["spoof"],
                "dwell_seconds": sc["dwell"],
                "track_id": sc["track"],
                "box": sc["box"]
            }]
        }
    }
    wire = (json.dumps(pkt) + "\n").encode("utf-8")
    s = socket.create_connection(("127.0.0.1", 9000), timeout=3.0)
    s.sendall(wire)
    s.close()
    print(f"📡 [SIMULATOR] Sent: {sc['name']} ({sc['status']}) on {sc['cam']}")


def main():
    print("🚀 Traffic Simulator Started. Injecting live events to TCP 9000...")
    for i in range(len(SCENARIOS)):
        send_event(SCENARIOS[i])
        time.sleep(1.0)
    print("✅ Initial burst finished!")


if __name__ == "__main__":
    main()

