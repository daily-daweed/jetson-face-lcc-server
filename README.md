<div align="center">

# 🖥️ Jetson Face LCC Server (Command Center & Dashboard)

**Async FastAPI, WebSockets, SQLite WAL & FAISS Backend for Edge DeepStream Face Surveillance**

[![Language: English](https://img.shields.io/badge/Docs-English-blue.svg)](README.md)
[![Language: Persian](https://img.shields.io/badge/Docs-%D9%81%D8%A7%D8%B1%D8%B3%DB%8C-green.svg)](README.fa.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Backend: FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](#system-architecture)
[![Edge Pipeline: DeepStream](https://img.shields.io/badge/Edge-DeepStream%20Pipeline-76B900.svg)](https://github.com/daily-daweed/jetson-deepstream-face-pipeline)

<br />

<img src="assets/dashboard_showcase.png" alt="Jetson Face LCC Server 2x2 Dashboard Showcase" width="840" />

*Composite 2×2 capture of the live web UI: **Live Command Dashboard** (real-time alerts & snapshots), **Edge Fleet & Topology**, **Personnel & Watchlists**, and **Analytics & Excel Reports**.*

</div>

---

## Table of Contents
- [Overview](#overview)
- [System Architecture](#system-architecture)
- [Core Capabilities & Modules](#core-capabilities--modules)
- [Project Structure](#project-structure)
- [Quick Start & Traffic Simulator](#quick-start--traffic-simulator)
- [Configuration & Environment Variables](#configuration--environment-variables)
- [Modular Ecosystem](#modular-ecosystem)
- [Contributions, Issues & Feedback](#-contributions-issues--feedback)
- [License](#license)

---

## Overview

**`jetson-face-lcc-server`** (*Local Command Center*) is the central surveillance backend and web command dashboard for the [**`jetson-deepstream-face-pipeline`**](https://github.com/daily-daweed/jetson-deepstream-face-pipeline) edge analytics nodes.

Designed for **on-premise / air-gapped deployments** (all frontend assets—Tailwind, Alpine.js, Chart.js—are bundled locally without external CDN dependencies), it combines an **asynchronous TCP event ingestion server (`:9000`)**, a **FastAPI REST & WebSocket hub (`:8000`)**, **SQLite WAL persistence**, **FAISS unknown-face clustering**, and **atomic edge gallery synchronization**.

---

## System Architecture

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

## Core Capabilities & Modules

* **⚡ Dual Async Server (`main.py`, `tcp_ingestion.py`):**
  * **TCP Socket Ingest (`:9000`):** Receives newline-delimited recognition packets (`KNOWN`, `UNKNOWN`, `SPOOF`), quality/confidence telemetry, and snapshots directly from edge gateways.
  * **Web UI & Swagger API (`:8000`):** Interactive API docs at `/docs` alongside live WebSocket alert/status broadcasting.
* **🔐 JWT Authentication & 4-Role RBAC (`core/auth.py`, `core/security.py`, `api/user_routes.py`):**
  * `bcrypt` password hashing + `HS256` JWT tokens enforcing role permissions (`ADMIN`, `SUPERVISOR`, `OPERATOR`, `VIEWER`).
* **🚨 Rule Engine & Watchlist Management (`services/rule_engine.py`, `api/rule_routes.py`):**
  * Configurable real-time triggers for **`BLACKLIST`**, **`RESTRICTED_ZONE`**, **`SPOOF`**, **`COVERED_FACE`**, **`AFTER_HOURS`**, and **`LOITERING`** rules.
* **🧩 FAISS Unknown-Face Clustering (`services/clustering_service.py`, `api/cluster_routes.py`):**
  * Automatically clusters recurring unknown visitors via FAISS similarity so operators can inspect, merge, or promote clusters directly into enrolled identities.
* **🛰️ Edge Fleet Telemetry & Atomic Gallery Sync (`services/fleet_service.py`, `services/edge_sync_service.py`, `api/fleet_routes.py`):**
  * Tracks Jetson/edge hardware status, FPS, and topology (`/topology`), while pushing enrolled face updates atomically with an offline pending-sync queue.
* **📊 Analytics & Excel Reporting (`services/report_service.py`, `api/report_routes.py`):**
  * Queryable historical logs, visual dashboards (`Chart.js`), and exportable Excel reports (`openpyxl` + `pandas`).
* **🧱 Standalone Air-Gapped Web UI (`app/templates/`, `app/static/vendor/`):**
  * Offline-ready pages: **Dashboard**, **Topology**, **Persons & Enrollment**, **Unknown Clusters**, **Reports**, **Users**, and **Login**.

---

## Project Structure

```text
jetson-face-lcc-server/
├── run.py                          # Portable launcher (works regardless of repo folder name)
├── run_lcc.sh                      # Shell startup script (:8000 Web / :9000 TCP)
├── simulate_traffic.py             # Synthetic multi-scenario TCP traffic & snapshot tester
├── requirements.txt
├── LICENSE
├── app/
│   ├── main.py                     # FastAPI app, lifespan, JWT RBAC middleware & WebSocket hub
│   ├── core/                       # Config, async SQLite WAL engine, JWT & RBAC guards
│   ├── db/init_db.py               # Schema bootstrap & default watchlists/rules/users seeding
│   ├── models/                     # SQLAlchemy models (Event, Alarm, Person, EdgeDevice, Rule, ...)
│   ├── schemas/                    # Pydantic validation schemas
│   ├── api/                        # Modular REST & web page routers
│   ├── services/                   # TCP ingest, clustering, rule engine, edge sync, Excel reports
│   ├── templates/                  # Offline-ready HTML UI (Tailwind + Alpine.js + Chart.js)
│   └── static/                     # Local CSS, JS & vendored frontend libraries
└── tests/                          # Phase 1–5 integration test scripts
```

---

## Quick Start & Traffic Simulator

### 1. Clone & Install Dependencies
```bash
git clone https://github.com/daily-daweed/jetson-face-lcc-server.git
cd jetson-face-lcc-server
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

*(Optional: For server-side face embedding extraction during UI enrollment, copy [`build_gallery_v4_optimized.py`](https://github.com/daily-daweed/jetson-deepstream-face-pipeline/blob/main/build_gallery_v4_optimized.py) and its ONNX models from `jetson-deepstream-face-pipeline` or point `JETSON_PIPELINE_DIR` to that checkout.)*

### 2. Launch the Command Center
```bash
# Optional: set persistent JWT secret for production
export LCC_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

./run_lcc.sh
# Or directly:
python3 run.py
```
* **Web Dashboard:** `http://127.0.0.1:8000` *(Default dev seed credentials: `admin` / `admin123` and `operator` / `operator123` — change immediately in production!)*
* **Swagger API Docs:** `http://127.0.0.1:8000/docs`
* **Edge TCP Ingest Port:** `0.0.0.0:9000`

### 3. Test Live Dashboard Without Edge Hardware
With the server running, inject synthetic KNOWN / UNKNOWN / SPOOF events with generated frames to preview live WebSocket alerts:
```bash
python3 simulate_traffic.py
```

---

## Configuration & Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LCC_WEB_HOST` / `LCC_WEB_PORT` | `0.0.0.0` / `8000` | FastAPI HTTP & WebSocket bind address/port |
| `LCC_TCP_HOST` / `LCC_TCP_PORT` | `0.0.0.0` / `9000` | Async TCP ingest server bind address/port |
| `LCC_SECRET_KEY` | Ephemeral random hex | JWT signing key (set explicitly in production) |
| `JETSON_GATEWAY_URL` | `http://127.0.0.1:8080` | Edge gateway/telemetry endpoint URL |
| `JETSON_PIPELINE_DIR` | Parent directory | Path to colocated `jetson-deepstream-face-pipeline` checkout |
| `LCC_REMOTE_EDGE_SYNC` | Auto-detected | Set `true` when edge nodes run on separate physical hosts |
| `LCC_METADATA_MAP_FILE` | `storage/gallery_metadata_map.json` | Optional JSON map for seeding folder-token personnel metadata |

---

## Modular Ecosystem

This repository is part of an end-to-end modular edge surveillance platform:

| Repository | Role | Link |
| :--- | :--- | :--- |
| **Jetson Face LCC Server** *(this repo)* | FastAPI dashboard, WebSockets, TCP ingest, FAISS clustering & reporting | Active |
| **DeepStream Face Pipeline** | Edge C++17 / DeepStream / CUDA / TensorRT / FAISS / Spillover Gateway | [daily-daweed/jetson-deepstream-face-pipeline](https://github.com/daily-daweed/jetson-deepstream-face-pipeline) |
| **RL Golden-Shot Selector** | Masked-PPO optimal-stopping & 2-shot fusion (`~3 µs/face` C++17 export) | [daily-daweed/deepstream-rl-frame-selector](https://github.com/daily-daweed/deepstream-rl-frame-selector) |
| **Virtual RTSP Camera Streamer** | MediaMTX + FFmpeg multi-camera RTSP test harness | [daily-daweed/virtual-rtsp-cameras](https://github.com/daily-daweed/virtual-rtsp-cameras) |
| **All-in-One Docker Suite** | Full Docker Compose + Git Submodules stack with live demo GIF | [daily-daweed/jetson-face-surveillance-suite](https://github.com/daily-daweed/jetson-face-surveillance-suite) |

---

## 🤝 Contributions, Issues & Feedback

If you run into any bugs, setup issues, or have ideas for UI/UX enhancements, clustering algorithms, or scaling improvements, **I would really appreciate your feedback and contributions—let's make this project better together!**

* **Found an issue or question?** Open an [Issue](https://github.com/daily-daweed/jetson-face-lcc-server/issues).
* **Have an improvement or PR?** Contributions across FastAPI endpoints, frontend dashboard templates, database migrations, or fleet sync are always welcome!

---

## License

Released under the [MIT License](LICENSE).
