"""Состояние «комнаты» документа на сервере (без зависимости от Django/Channels).

Сервер хранит авторитетную копию документа и историю принятых правок.
Клиент присылает правку вместе с номером ревизии, на которой она основана;
сервер прогоняет её через все более новые правки (OT), применяет и
рассылает всем. Благодаря этому все клиенты сходятся к одному тексту.

Ограничение: состояние хранится в памяти процесса, поэтому приложение
нужно запускать ОДНИМ процессом Daphne (Redis нужен только как канальный
слой для рассылки внутри этого процесса).
"""
import asyncio
import json
import logging
import uuid

from .delta import Delta

log = logging.getLogger(__name__)

SAVE_DELAY = 1.5            # секунд тишины перед автосохранением
MAX_HISTORY = 1000          # сколько последних правок помним для OT
MAX_DOC_LENGTH = 1_000_000  # символов (UTF-16 units)


class ResyncNeeded(Exception):
    """Клиент отстал/прислал мусор — ему нужно заново получить документ."""


class Room:
    def __init__(self, doc_id, doc, save_func):
        self.doc_id = doc_id
        self.doc = doc            # Delta, состоящая только из insert
        self.rev = 0              # номер текущей ревизии
        self.base_rev = 0         # ревизия, с которой начинается history
        self.history = []         # history[i] — правка, давшая ревизию base_rev+i+1
        self.users = {}           # cid -> {"channel": str, "name": str}
        self.lock = asyncio.Lock()
        self._save = save_func    # async (doc_id, json_text) -> None
        self._dirty = False
        self._save_task = None

    def add_user(self, channel_name, name):
        cid = uuid.uuid4().hex[:8]
        self.users[cid] = {"channel": channel_name, "name": name}
        return cid

    def remove_user(self, cid):
        self.users.pop(cid, None)

    def user_list(self):
        return [{"cid": cid, "name": u["name"]} for cid, u in self.users.items()]

    def apply_client_edit(self, rev, delta):
        """Принять правку клиента. Вызывать под self.lock.

        Возвращает (новая_ревизия, преобразованная_дельта).
        """
        if rev < self.base_rev or rev > self.rev:
            raise ResyncNeeded("unknown revision")
        for past in self.history[rev - self.base_rev:]:
            # раньше принятые правки имеют приоритет при вставке в одну точку
            delta = past.transform(delta, True)
        if delta.base_length() > self.doc.length():
            raise ResyncNeeded("edit is out of document bounds")
        new_doc = self.doc.compose(delta)
        if not new_doc.is_document() or new_doc.length() > MAX_DOC_LENGTH:
            raise ResyncNeeded("edit rejected")
        last = new_doc.ops[-1] if new_doc.ops else None
        if not last or not isinstance(last.get("insert"), str) or not last["insert"].endswith("\n"):
            raise ResyncNeeded("document must end with a newline")
        self.doc = new_doc
        self.history.append(delta)
        self.rev += 1
        if len(self.history) > MAX_HISTORY:
            drop = len(self.history) - MAX_HISTORY
            del self.history[:drop]
            self.base_rev += drop
        self._dirty = True
        self._schedule_save()
        return self.rev, delta

    def _schedule_save(self):
        if self._save_task is None or self._save_task.done():
            self._save_task = asyncio.ensure_future(self._delayed_save())

    async def _delayed_save(self):
        await asyncio.sleep(SAVE_DELAY)
        try:
            await self.flush()
        except Exception:
            pass  # flush уже залогировал ошибку, _dirty остался True

    async def flush(self):
        """Записать документ в БД, если есть несохранённые изменения."""
        if not self._dirty:
            return
        self._dirty = False
        snapshot = json.dumps(self.doc.to_json())
        try:
            await self._save(self.doc_id, snapshot)
        except Exception:
            self._dirty = True
            log.exception("failed to save document %s", self.doc_id)
            raise

    def cancel_pending_save(self):
        task = self._save_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()


ROOMS = {}


def get_or_create_room(doc_id, stored_content, save_func):
    """Нет await между проверкой и вставкой — гонок нет."""
    room = ROOMS.get(doc_id)
    if room is None:
        room = Room(doc_id, Delta.from_stored(stored_content), save_func)
        ROOMS[doc_id] = room
    return room


async def release_room(room, cid):
    """Убрать пользователя; если он был последним — сохранить и закрыть комнату."""
    room.remove_user(cid)
    if room.users:
        return
    room.cancel_pending_save()
    try:
        await room.flush()
    finally:
        # пока шёл flush, мог подключиться новый пользователь
        if not room.users and ROOMS.get(room.doc_id) is room:
            del ROOMS[room.doc_id]
