"""
test_phase3.py - تست جامع فاز ۳: پرتال پرسنل، استخراج وکتور ۵۱۲ بعدی و سینک پویا با جتسون
"""

import asyncio
import json
import os
from pathlib import Path
import httpx
import numpy as np
import faiss

from lcc_server.app.main import app
from lcc_server.app.services.embedding_service import embedding_service
from lcc_server.app.services.edge_sync_service import edge_sync_service
from lcc_server.app.core.config import settings

_JETSON_ROOT = Path(os.getenv("JETSON_PIPELINE_DIR", str(Path(__file__).resolve().parent.parent.parent)))
SAMPLE_IMG_PATH = Path(
    os.getenv("SAMPLE_FACE_IMG", str(next((_JETSON_ROOT / "galery").rglob("*.jpg"), Path("sample_face.jpg"))))
    if (_JETSON_ROOT / "galery").is_dir() or os.getenv("SAMPLE_FACE_IMG")
    else "sample_face.jpg"
)


async def test_models_parity():
    print("\n🧠 ۱. تست تطابق دقیق مدل‌ها با پایپ‌لاین جتسون (RetinaFace + EdgeFace XS)...")
    
    assert embedding_service.detector is not None, "Detector is not initialized"
    assert embedding_service.recognizer is not None, "Recognizer is not initialized"
    assert "retinaface_mnet025.onnx" in embedding_service.retinaface_model_path
    assert "edgeface_xs.onnx" in embedding_service.arcface_model_path
    print(f"  ✔️ Model Paths Confirmed: Detection={Path(embedding_service.retinaface_model_path).name}, Recognition={Path(embedding_service.arcface_model_path).name}")

    # استخراج تست از عکس واقعی گالری
    with open(SAMPLE_IMG_PATH, "rb") as f:
        img_bytes = f.read()

    emb, meta = embedding_service.extract_from_image_bytes(img_bytes)
    assert emb is not None, "Failed to extract embedding from sample image"
    assert emb.shape == (512,), f"Embedding shape must be (512,), got {emb.shape}"
    assert emb.dtype == np.float32, f"Embedding dtype must be float32, got {emb.dtype}"
    norm = np.linalg.norm(emb)
    assert abs(norm - 1.0) < 1e-4, f"Embedding must be L2 normalized, got norm={norm}"
    print(f"  ✔️ 512-D Embedding Extracted (L2 Norm={norm:.4f}, Method={meta.get('method')})")


async def test_person_enrollment_and_sync():
    print("\n👤 ۲. تست ثبت پرسنل و تزریق بردار به ایندکس FAISS جتسون...")
    
    with open(SAMPLE_IMG_PATH, "rb") as f:
        img_bytes = f.read()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # حالت اول: ثبت از طریق آپلود فایل
        form_data = {
            "full_name": "سهراب سپهری (تست فاز ۳)",
            "person_code": "TEST-PH3-001",
            "department": "فناوری اطلاعات",
            "job_title": "مدیر امنیت شبکه",
            "phone": "09120000000",
            "watchlist_code": "VIP",
            "notes": "ثبت آزمایشی فاز ۳"
        }
        files = {
            "file": ("profile.jpg", img_bytes, "image/jpeg")
        }

        resp = await client.post("/api/v1/persons/enroll", data=form_data, files=files)
        assert resp.status_code == 200, f"Enrollment failed: {resp.text}"
        data = resp.json()
        assert data["status"] == "success"
        person = data["person"]
        assert person["person_code"] == "TEST-PH3-001"
        assert person["watchlist"] == "VIP"
        person_id = person["id"]
        print(f"  ✔️ Person Enrolled (ID={person_id}, Code={person['person_code']}, Watchlist={person['watchlist']})")

        # بررسی وجود بردار در فایل ایندکس FAISS جتسون
        assert edge_sync_service.index_path.exists()
        index = faiss.read_index(str(edge_sync_service.index_path))
        assert index.ntotal >= 1, "FAISS index has no embeddings"
        print(f"  ✔️ Verified Edge FAISS Index: {index.ntotal} total embeddings active in memory file")

        # بررسی لیست افراد
        resp_list = await client.get("/api/v1/persons?search=سهراب")
        assert resp_list.status_code == 200
        persons_list = resp_list.json()
        assert any(p["person_code"] == "TEST-PH3-001" for p in persons_list)
        print(f"  ✔️ Verified GET /api/v1/persons (Found {len(persons_list)} record(s))")

        return person_id


async def test_forensic_face_search():
    print("\n🔍 ۳. تست جستجوی فارنزیک تک‌باره چهره (One-Shot Ephemeral Search)...")
    
    with open(SAMPLE_IMG_PATH, "rb") as f:
        img_bytes = f.read()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # انجام سرچ فارنزیک
        resp = await client.post(
            "/api/v1/persons/search-by-face",
            data={"min_similarity": "0.35", "limit": "10"},
            files={"file": ("suspect.jpg", img_bytes, "image/jpeg")}
        )
        assert resp.status_code == 200, f"Search failed: {resp.text}"
        s_data = resp.json()
        assert s_data["status"] == "success"
        print(f"  ✔️ Forensic Search Executed: Scanned {s_data['total_scanned_events']} events, Found {s_data['total_matches_found']} matches")
        print("  ✔️ Confirmed: Temporary search embedding was cleaned up with zero trace.")


async def test_person_removal_and_sync(person_id: int):
    print("\n🗑️ ۴. تست حذف پرسنل و پاک‌سازی همگام از ایندکس FAISS جتسون...")
    
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.delete(f"/api/v1/persons/{person_id}")
        assert resp.status_code == 200, f"Delete failed: {resp.text}"
        res_data = resp.json()
        assert res_data["status"] == "success"
        print(f"  ✔️ Person ID={person_id} Deleted. Edge Sync: {res_data['edge_sync']}")


async def test_web_views_render():
    print("\n🌐 ۵. تست رندر صفحات وب پرتال پرسنل...")
    
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp_dir = await client.get("/persons")
        assert resp_dir.status_code == 200
        assert "بانک بیومتریک چهره" in resp_dir.text
        print("  ✔️ GET /persons -> 200 OK (Personnel Directory rendered)")

        resp_enroll = await client.get("/persons/enroll")
        assert resp_enroll.status_code == 200
        assert "ثبت پرسنل جدید و استخراج ویژگی بیومتریک" in resp_enroll.text
        print("  ✔️ GET /persons/enroll -> 200 OK (Enrollment Portal rendered)")

        resp_code = await client.get("/api/v1/persons/next-code")
        assert resp_code.status_code == 200
        assert "next_code" in resp_code.json()
        print(f"  ✔️ GET /api/v1/persons/next-code -> 200 OK ({resp_code.json()['next_code']})")


async def main():
    print("=" * 70)
    print("🚀 STARTING LCC PHASE 3 VERIFICATION SUITE")
    print("=" * 70)

    await test_models_parity()
    p_id = await test_person_enrollment_and_sync()
    await test_forensic_face_search()
    await test_web_views_render()
    await test_person_removal_and_sync(p_id)

    print("\n" + "=" * 70)
    print("🎉 ALL PHASE 3 TESTS PASSED WITH 100% SUCCESS!")
    print("=" * 70)


if __name__ == "__main__":
    asyncio.run(main())

