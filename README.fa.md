<div dir="rtl" align="right">

<div align="center">

# 🖥️ سرور مرکزی و داشبورد مدیریت نظارت تصویری LCC (`jetson-face-lcc-server`)

**بک‌اند ناهمگام FastAPI، WebSockets، SQLite WAL و FAISS برای پایپ‌لاین‌های تشخیص چهره لبه**

[![Language: English](https://img.shields.io/badge/Docs-English-blue.svg)](README.md)
[![Language: Persian](https://img.shields.io/badge/Docs-%D9%81%D8%A7%D8%B1%D8%B3%DB%8C-green.svg)](README.fa.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Backend: FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](#معماری-سیستم)
[![Edge Pipeline: DeepStream](https://img.shields.io/badge/Edge-DeepStream%20Pipeline-76B900.svg)](https://github.com/daily-daweed/jetson-deepstream-face-pipeline)

<br />

<img src="assets/dashboard_showcase.png" alt="نمایش یکپارچه بخش‌های مختلف وب‌داشبورد LCC" width="840" />

*نمایش ترکیبی ۴ بخش کلیدی رابط کاربری وب: **داشبورد مانیتورینگ زنده و هشدارها**، **توپولوژی و تله‌متری ناوگان لبه**، **مدیریت پرسنل و لیست‌های مراقبت**، و **مرکز گزارش‌های تحلیلی و خروجی اکسل**.*

</div>

---

## فهرست مطالب
- [معرفی سیستم](#معرفی-سیستم)
- [معماری سیستم](#معماری-سیستم)
- [قابلیت‌ها و ماژول‌های کلیدی](#قابلیت‌ها-و-ماژول‌های-کلیدی)
- [ساختار پروژه](#ساختار-پروژه)
- [راه‌اندازی سریع و شبیه‌ساز ترافیک](#راه‌اندازی-سریع-و-شبیه‌ساز-ترافیک)
- [تنظیمات و متغیرهای محیطی](#تنظیمات-و-متغیرهای-محیطی)
- [اکوسیستم چندریپویی](#اکوسیستم-چندریپویی)
- [گزارش مشکل، پیشنهاد و مشارکت](#-گزارش-مشکل-پیشنهاد-و-مشارکت)
- [لایسنس](#لایسنس)

---

## معرفی سیستم

پروژه **`jetson-face-lcc-server`** (*Local Command Center*) سرور مرکزی، موتور قوانین و وب‌داشبورد مانیتورینگ برای نودهای پردازش لبه در ریپوی [**`jetson-deepstream-face-pipeline`**](https://github.com/daily-daweed/jetson-deepstream-face-pipeline) است.

این سیستم برای **محیط‌های عملیاتی و شبکه‌های ایزوله (Air-Gapped)** طراحی شده (تمام فایل‌های رابط کاربری مثل Tailwind، Alpine.js و Chart.js به‌صورت لوکال باندل شده‌اند و نیازی به اینترنت/CDN نیست) و شامل **سرور دریافت رویداد TCP (`:9000`)**، **وب‌داشبورد و REST API مبتنی بر FastAPI + WebSockets (`:8000`)**، **دیتابیس SQLite WAL**، **خوشه‌بندی افراد ناشناس با FAISS** و **همگام‌سازی خودکار گالری لبه** است.

---

## معماری سیستم

```mermaid
flowchart LR
    EDGE["Jetson Edge Node (jetson-deepstream-face-pipeline)"] -->|"TCP JSON + Base64 Snapshots (:9000)"| TCP["tcp_ingestion.py (Async Server)"]
    TCP --> RULE["rule_engine.py (Watchlists, Zones, Spoof, Loitering)"]
    RULE --> DB[("SQLite WAL (lcc.db) + Local Snapshots")]
    RULE -->|"Live Alerts & Events"| WS["websocket_manager.py -> Web Dashboard (:8000)"]
    DB --> CLUSTER["clustering_service.py (FAISS Unknown Clustering)"]
    DB --> REPORT["report_service.py (Excel / Pandas Analytics)"]
    SYNC["edge_sync_service.py & gallery_sync_service.py"] <-->|"Gallery Sync & Pending Queue"| EDGE
    SIM["simulate_traffic.py (Synthetic Burst Tester)"] -.->|"Optional Test Traffic (:9000)"| TCP
```

---

## قابلیت‌ها و ماژول‌های کلیدی

* **⚡ سرور دوگانه ناهمگام (`main.py`, `tcp_ingestion.py`):**
  * **دریافت پکت TCP (`:9000`):** دریافت مستقیم رویدادهای `KNOWN`، `UNKNOWN`، `SPOOF`، امتیاز کیفیت و تصاویر از درگاه جتسون (`service_gateway.py`).
  * **وب‌داشبورد و مستندات API (`:8000`):** داشبورد لحظه‌ای با WebSocket و مستندات Swagger روی `/docs`.
* **🔐 احراز هویت JWT و سطح دسترسی RBAC (`core/auth.py`, `api/user_routes.py`):**
  * هش رمز عبور با `bcrypt` و ۴ سطح دسترسی (`ADMIN`، `SUPERVISOR`، `OPERATOR`، `VIEWER`).
* **🚨 موتور قوانین امنیتی و لیست‌های مراقبت (`services/rule_engine.py`, `api/rule_routes.py`):**
  * پشتیبانی از قوانین **`BLACKLIST`**، **`RESTRICTED_ZONE`**، **`SPOOF`**، **`COVERED_FACE`**، **`AFTER_HOURS`** و **`LOITERING`**.
* **🧩 خوشه‌بندی افراد ناشناس با FAISS (`services/clustering_service.py`, `api/cluster_routes.py`):**
  * گروه‌بندی خودکار افراد ناشناس تکراری در کلاسترهای مجزا با قابلیت ادغام یا ارتقای مستقیم به پرسنل شناخته‌شده.
* **🛰️ مدیریت ناوگان لبه و همگام‌سازی گالری (`services/fleet_service.py`, `services/edge_sync_service.py`):**
  * مانیتورینگ وضعیت سلامت و توپولوژی نودهای جتسون (`/topology`) + همگام‌سازی اتمیک گالری با صف آفلاین.
* **📊 گزارش‌گیری تحلیلی و خروجی اکسل (`services/report_service.py`, `api/report_routes.py`):**
  * گزارش تردد، نمودارهای تحلیلی و خروجی مستقیم فایل Excel (`openpyxl` + `pandas`).

---

## ساختار پروژه

```text
jetson-face-lcc-server/
├── run.py                          # لانچر مستقل (قابل اجرا با هر نام پوشه بعد از کلون)
├── run_lcc.sh                      # اسکریپت اجرای سرور (:8000 وب / :9000 TCP)
├── simulate_traffic.py             # شبیه‌ساز ترافیک زنده روی پورت ۹۰۰۰ برای تست داشبورد
├── requirements.txt
├── LICENSE
├── app/
│   ├── main.py                     # هسته FastAPI، میدل‌ور احراز هویت JWT و WebSocket
│   ├── core/                       # تنظیمات، دیتابیس async SQLite WAL و امنیت
│   ├── db/init_db.py               # ساخت جداول و داده‌های پایه اولیه
│   ├── models/                     # مدل‌های SQLAlchemy (Event, Alarm, Person, EdgeDevice, ...)
│   ├── schemas/                    # اسکیماهای Pydantic
│   ├── api/                        # روترهای REST API و صفحات وب
│   ├── services/                   # سرویس‌های TCP، خوشه‌بندی، قوانین، همگام‌سازی و اکسل
│   ├── templates/                  # صفحات HTML آفلاین (Tailwind + Alpine.js + Chart.js)
│   └── static/                     # فایل‌های استاتیک و کتابخانه‌های لوکال
└── tests/                          # تست‌های یکپارچه‌سازی فاز ۱ تا ۵
```

---

## راه‌اندازی سریع و شبیه‌ساز ترافیک

### ۱. کلون و نصب وابستگی‌ها
```bash
git clone https://github.com/daily-daweed/jetson-face-lcc-server.git
cd jetson-face-lcc-server
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

*(اختیاری: برای استخراج امبدینگ در ثبت‌نام چهره از داخل پنل وب، فایل [`build_gallery_v4_optimized.py`](https://github.com/daily-daweed/jetson-deepstream-face-pipeline/blob/main/build_gallery_v4_optimized.py) و مدل‌های ONNX آن را از ریپوی `jetson-deepstream-face-pipeline` کپی کنید یا مسیر را با `JETSON_PIPELINE_DIR` بدهید.)*

### ۲. اجرای سرور مرکزی
```bash
# اختیاری: تنظیم کلید ثابت JWT در محیط عملیاتی
export LCC_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

./run_lcc.sh
# یا مستقیماً:
python3 run.py
```
* **وب‌داشبورد:** `http://127.0.0.1:8000` *(کاربران پیش‌فرض تست: `admin` / `admin123` و `operator` / `operator123` — در محیط واقعی حتماً تغییر دهید!)*
* **مستندات Swagger API:** `http://127.0.0.1:8000/docs`
* **پورت دریافت پکت از لبه:** `0.0.0.0:9000`

### ۳. تست داشبورد بدون نیاز به سخت‌افزار جتسون
وقتی سرور بالا است، برای دیدن رویدادها و آلارم‌های زنده در داشبورد اجرا کنید:
```bash
python3 simulate_traffic.py
```

---

## تنظیمات و متغیرهای محیطی

| متغیر | پیش‌فرض | توضیح |
| :--- | :--- | :--- |
| `LCC_WEB_HOST` / `LCC_WEB_PORT` | `0.0.0.0` / `8000` | آدرس و پورت وب‌داشبورد و WebSocket |
| `LCC_TCP_HOST` / `LCC_TCP_PORT` | `0.0.0.0` / `9000` | پورت دریافت رویدادها از سرویس `service_gateway.py` |
| `LCC_SECRET_KEY` | تصادفی در هر اجرا | کلید امضای توکن‌های JWT (در تولید مقدار ثابت بدهید) |
| `JETSON_GATEWAY_URL` | `http://127.0.0.1:8080` | آدرس ارتباط با درگاه جتسون |
| `JETSON_PIPELINE_DIR` | پوشه والد | مسیر ریپوی `jetson-deepstream-face-pipeline` روی سیستم |
| `LCC_REMOTE_EDGE_SYNC` | تشخیص خودکار | برای همگام‌سازی شبکه وقتی جتسون روی ماشین جداست `true` بگذارید |
| `LCC_METADATA_MAP_FILE` | `storage/gallery_metadata_map.json` | فایل JSON اختیاری نگاشت نام پوشه‌های گالری به اطلاعات پرسنلی |

---

## اکوسیستم چندریپویی

این پروژه بخشی از یک پلتفرم ماژولار نظارت تصویری هوشمند است:

| ماژول / ریپو | نقش در سیستم | لینک |
| :--- | :--- | :--- |
| **Jetson Face LCC Server** *(همین ریپو)* | وب‌داشبورد FastAPI، WebSockets، سرور TCP، خوشه‌بندی FAISS و گزارش اکسل | فعال |
| **DeepStream Face Pipeline** | هسته پردازش لبه C++17 / DeepStream / CUDA / TensorRT / FAISS / Gateway | [daily-daweed/jetson-deepstream-face-pipeline](https://github.com/daily-daweed/jetson-deepstream-face-pipeline) |
| **RL Golden-Shot Selector** | آموزش عامل Masked-PPO، رگرسور کیفیت و اکسپورت هدر C++17 | [daily-daweed/deepstream-rl-frame-selector](https://github.com/daily-daweed/deepstream-rl-frame-selector) |
| **شبیه‌ساز دوربین مجازی RTSP** | استریم چنددوربینه MediaMTX + FFmpeg برای تست پایپ‌لاین | [daily-daweed/virtual-rtsp-cameras](https://github.com/daily-daweed/virtual-rtsp-cameras) |
| **پکیج جامع داکر (All-in-One Suite)** | اجرای یکجای کل ۴ ماژول با Docker Compose + ساب‌ماژول‌ها | [daily-daweed/jetson-face-surveillance-suite](https://github.com/daily-daweed/jetson-face-surveillance-suite) |

---

## 🤝 گزارش مشکل، پیشنهاد و مشارکت

اگر هنگام نصب یا اجرا به مشکلی برخوردید، باگی پیدا کردید یا پیشنهاد و ایده‌ای برای بهبود داشبورد، خوشه‌بندی یا امکانات جدید دارید، **خیلی خوشحال و ممنون می‌شوم مشارکت کنید تا این پروژه را با هم بهتر و کامل‌تر کنیم!**

* **برخورد با مشکل یا سوال:** لطفاً یک [Issue](https://github.com/daily-daweed/jetson-face-lcc-server/issues) باز کنید.
* **پیشنهاد و توسعه:** چه در بک‌اند FastAPI، رابط کاربری داشبورد، قوانین امنیتی یا همگام‌سازی ناوگان لبه، **Pull Request**ها و ایده‌های شما باعث رشد پروژه می‌شوند.

---

## لایسنس

منتشرشده تحت [لایسنس MIT](LICENSE).

</div>
