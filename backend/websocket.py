from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from api.auth import _resolve_user_from_token
from models.database import db_manager
from models.user import User
import json
from loguru import logger

router = APIRouter()


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[WebSocket, User] = {}

    async def connect(self, websocket: WebSocket, user: User):
        await websocket.accept(subprotocol="finance.jwt")
        self.active_connections[websocket] = user
        logger.info(f"WebSocket connected, total: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        self.active_connections.pop(websocket, None)
        logger.info(f"WebSocket disconnected, total: {len(self.active_connections)}")

    async def send_personal_message(self, message: dict, websocket: WebSocket):
        await websocket.send_text(json.dumps(message, ensure_ascii=False, default=str))

    async def broadcast(self, message: dict):
        disconnected = []
        data = message["data"]
        center_id, user_id = data.get("center_id"), data.get("user_id")
        for connection, user in list(self.active_connections.items()):
            if user_id:
                if user.user_id != user_id:
                    continue
            elif not center_id or (user.center_id != center_id and user.role not in {"admin", "cfo"}):
                continue
            try:
                await connection.send_text(json.dumps(message, ensure_ascii=False, default=str))
            except Exception:
                disconnected.append(connection)
        for conn in disconnected:
            self.disconnect(conn)

    async def send_alert(self, alert_data: dict):
        await self.broadcast({"type": "alert", "data": alert_data})

    async def send_approval(self, approval_data: dict):
        await self.broadcast({"type": "approval", "data": approval_data})

    async def send_notification(self, notification_data: dict):
        await self.broadcast({"type": "notification", "data": notification_data})


ws_manager = ConnectionManager()


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    protocols = websocket.scope.get("subprotocols", [])
    if len(protocols) != 2 or protocols[0] != "finance.jwt":
        await websocket.close(code=1008)
        return
    try:
        async with db_manager.async_session_factory() as db:
            user = await _resolve_user_from_token(protocols[1], db)
    except HTTPException:
        await websocket.close(code=1008)
        return
    await ws_manager.connect(websocket, user)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                msg_type = msg.get("type", "ping")
                if msg_type == "ping":
                    await ws_manager.send_personal_message({"type": "pong"}, websocket)
            except json.JSONDecodeError:
                await ws_manager.send_personal_message(
                    {"type": "error", "message": "Invalid JSON"}, websocket
                )
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
