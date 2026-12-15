#!/bin/bash
# ==============================================================================
# run_lcc.sh - اسکریپت اجرای سرور مانیتورینگ مرکزی و وب‌داشبورد LCC
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# بررسی و فعال‌سازی محیط مجازی (در صورت وجود venv محلی؛ در غیر این صورت استفاده از python3 فعال)
PYTHON_BIN="python3"
if [ -x "venv/bin/python" ]; then
    PYTHON_BIN="venv/bin/python"
elif [ -x ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
fi

export LCC_WEB_HOST="${LCC_WEB_HOST:-0.0.0.0}"
export LCC_WEB_PORT="${LCC_WEB_PORT:-8000}"
export LCC_TCP_HOST="${LCC_TCP_HOST:-0.0.0.0}"
export LCC_TCP_PORT="${LCC_TCP_PORT:-9000}"

echo "======================================================================"
echo "🚀 راه‌اندازی سرور مرکزی نظارت تصویری LCC (FastAPI + SQLite WAL)"
echo "📡 پورت دریافت پکت‌های TCP سوکت لبه: $LCC_TCP_PORT"
echo "🌐 پورت داشبورد و وب‌سرویس REST: http://$LCC_WEB_HOST:$LCC_WEB_PORT"
echo "📄 مستندات تعاملی Swagger API: http://127.0.0.1:$LCC_WEB_PORT/docs"
echo "======================================================================"

exec "$PYTHON_BIN" "$SCRIPT_DIR/run.py"

