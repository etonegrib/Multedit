import json
import re
from datetime import datetime, timezone as dt_timezone

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.utils import timezone

from . import room as room_mod
from .delta import Delta, DeltaError
from .models import Document

MAX_MESSAGE_SIZE = 1_000_000   # символов в одном сообщении WebSocket
MAX_CHAT_LENGTH = 1000


def _image_re():
    return re.compile(
        r"^" + re.escape(settings.MEDIA_URL) + r"doc_images/[0-9a-f]{32}\.(jpg|png|gif|webp)$"
    )


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


@database_sync_to_async
def _save_content(doc_id, content):
    # update() обходит auto_now, поэтому updated_at выставляем явно
    Document.objects.filter(id=doc_id).update(content=content, updated_at=timezone.now())


@database_sync_to_async
def _load_document(user_id, doc_id):
    """Текст документа, если он есть и у пользователя есть доступ, иначе None."""
    from django.contrib.auth import get_user_model

    doc = Document.objects.filter(id=doc_id).first()
    user = get_user_model().objects.filter(pk=user_id).first()
    if doc is None or user is None or not doc.user_can_access(user):
        return None
    return doc.content


class DocConsumer(AsyncWebsocketConsumer):
    room = None
    cid = None

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=4401)
            return

        self.doc_id = int(self.scope["url_route"]["kwargs"]["doc_id"])
        self.group = f"doc_{self.doc_id}"
        self.username = user.get_username()   # имя берём с сервера, а не от клиента

        content = await _load_document(user.pk, self.doc_id)
        if content is None:          # нет документа или нет доступа — не различаем
            await self.close(code=4404)
            return

        self.room = room_mod.get_or_create_room(self.doc_id, content, _save_content)
        await self.accept()
        async with self.room.lock:
            await self.channel_layer.group_add(self.group, self.channel_name)
            self.cid = self.room.add_user(self.channel_name, self.username)
            await self.send_init()
        await self.broadcast_users()

    async def disconnect(self, code):
        room, cid = self.room, self.cid
        if room is None or cid is None:
            return
        self.room = None
        await self.channel_layer.group_discard(self.group, self.channel_name)
        try:
            await room_mod.release_room(room, cid)
        finally:
            if room.users:
                await self.channel_layer.group_send(
                    self.group, {"type": "user_list", "users": room.user_list()}
                )

    async def send_init(self):
        room = self.room
        await self.send_json({
            "type": "init",
            "ops": room.doc.to_json(),
            "rev": room.rev,
            "you": self.cid,
            "users": room.user_list(),
        })

    async def send_json(self, payload):
        await self.send(text_data=json.dumps(payload))

    async def receive(self, text_data=None, bytes_data=None):
        if self.room is None:
            return
        if text_data is None or len(text_data) > MAX_MESSAGE_SIZE:
            await self.close(code=1009)
            return
        try:
            data = json.loads(text_data)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")

        if kind == "edit":
            await self.handle_edit(data)
        elif kind == "cursor":
            pos = data.get("pos")
            if _is_int(pos) and 0 <= pos <= self.room.doc.length():
                await self.channel_layer.group_send(self.group, {
                    "type": "cursor_move", "cid": self.cid,
                    "username": self.username, "pos": pos,
                })
        elif kind == "chat":
            text = str(data.get("text", "")).strip()[:MAX_CHAT_LENGTH]
            if text:
                await self.channel_layer.group_send(self.group, {
                    "type": "chat_message", "username": self.username, "text": text,
                })
        elif kind == "save":
            try:
                await self.room.flush()
            except Exception:
                await self.send_json({"type": "save_error"})
            else:
                await self.send_json({
                    "type": "saved",
                    "at": datetime.now(dt_timezone.utc).isoformat(),
                })

    async def handle_edit(self, data):
        room = self.room
        rev = data.get("rev")
        try:
            if not _is_int(rev):
                raise room_mod.ResyncNeeded("bad rev")
            try:
                delta = Delta.from_json(data.get("delta"), image_re=_image_re())
            except DeltaError as exc:
                raise room_mod.ResyncNeeded(str(exc))
            async with room.lock:       # правки обрабатываются строго по очереди
                new_rev, transformed = room.apply_client_edit(rev, delta)
                await self.channel_layer.group_send(self.group, {
                    "type": "doc_edit", "delta": transformed.to_json(),
                    "rev": new_rev, "sender": self.channel_name,
                })
        except room_mod.ResyncNeeded:
            async with room.lock:
                await self.send_init()

    # --- события группы ---
    async def doc_edit(self, event):
        if event["sender"] == self.channel_name:
            await self.send_json({"type": "ack", "rev": event["rev"]})
        else:
            await self.send_json({"type": "edit", "delta": event["delta"], "rev": event["rev"]})

    async def cursor_move(self, event):
        if event["cid"] == self.cid:
            return
        await self.send_json({
            "type": "cursor", "cid": event["cid"],
            "username": event["username"], "pos": event["pos"],
        })

    async def chat_message(self, event):
        await self.send_json({"type": "chat", "username": event["username"], "text": event["text"]})

    async def broadcast_users(self):
        await self.channel_layer.group_send(
            self.group, {"type": "user_list", "users": self.room.user_list()}
        )

    async def user_list(self, event):
        await self.send_json({"type": "users", "users": event["users"]})
