import asyncio
import json
import logging
from typing import List, Dict, Any
from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger("lcc.websocket")


class WebSocketManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        async with self._lock:
            self.active_connections.append(websocket)
        logger.info(f"🌐 [WebSocket] Client connected. Active clients: {len(self.active_connections)}")

    async def disconnect(self, websocket: WebSocket):
        async with self._lock:
            if websocket in self.active_connections:
                self.active_connections.remove(websocket)
        logger.info(f"🌐 [WebSocket] Client disconnected. Remaining clients: {len(self.active_connections)}")

    async def broadcast(self, message: Dict[str, Any]):
        """Broadcast JSON message to all connected clients."""
        text = json.dumps(message, ensure_ascii=False)
        disconnected = []
        
        async with self._lock:
            for connection in self.active_connections:
                try:
                    await connection.send_text(text)
                except Exception as e:
                    logger.warning(f"⚠️ Failed to send to websocket client: {e}")
                    disconnected.append(connection)
            
            for conn in disconnected:
                if conn in self.active_connections:
                    self.active_connections.remove(conn)

    async def broadcast_event(self, event_data: Dict[str, Any]):
        """Helper to broadcast a new face transit event."""
        payload = {
            "type": "NEW_EVENT",
            "data": event_data
        }
        await self.broadcast(payload)

    async def broadcast_alarm(self, alarm_data: Dict[str, Any]):
        """Helper to broadcast a security alarm."""
        payload = {
            "type": "NEW_ALARM",
            "data": alarm_data
        }
        await self.broadcast(payload)

    async def broadcast_stats(self, stats_data: Dict[str, Any]):
        """Helper to broadcast updated KPI statistics."""
        payload = {
            "type": "STATS_UPDATE",
            "data": stats_data
        }
        await self.broadcast(payload)


ws_manager = WebSocketManager()

