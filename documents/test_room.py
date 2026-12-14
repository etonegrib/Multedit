import asyncio
import json
import random
from collections import deque

import pytest

from documents import room as room_mod
from documents.delta import Delta
from documents.room import ResyncNeeded, Room
from documents.test_delta import canon, rand_delta


def make_room(text="Hello\n", saved=None):
    async def save(doc_id, content):
        if saved is not None:
            saved.append((doc_id, content))
    return Room(1, Delta([{"insert": text}]), save)


def run(coro):
    return asyncio.run(coro)


def test_concurrent_inserts_same_position_are_ordered_by_arrival():
    async def scenario():
        room = make_room()
        a = Delta([{"insert": "A"}])
        b = Delta([{"insert": "B"}])
        room.apply_client_edit(0, a)
        rev, transformed = room.apply_client_edit(0, b)   # b основана на ревизии 0
        assert rev == 2
        assert room.doc.ops == [{"insert": "ABHello\n"}]
        assert transformed.ops == [{"retain": 1}, {"insert": "B"}]
    run(scenario())


def test_unknown_revision_requires_resync():
    async def scenario():
        room = make_room()
        with pytest.raises(ResyncNeeded):
            room.apply_client_edit(5, Delta([{"insert": "x"}]))
        with pytest.raises(ResyncNeeded):
            room.apply_client_edit(-1, Delta([{"insert": "x"}]))
    run(scenario())


def test_out_of_bounds_and_missing_newline_rejected():
    async def scenario():
        room = make_room("Hi\n")
        with pytest.raises(ResyncNeeded):
            room.apply_client_edit(0, Delta([{"retain": 2}, {"delete": 5}]))
        with pytest.raises(ResyncNeeded):
            room.apply_client_edit(0, Delta([{"retain": 2}, {"delete": 1}]))  # удалил бы \n
        assert room.rev == 0 and room.doc.ops == [{"insert": "Hi\n"}]
    run(scenario())


def test_autosave_after_edit(monkeypatch):
    monkeypatch.setattr(room_mod, "SAVE_DELAY", 0.05)

    async def scenario():
        saved = []
        room = make_room(saved=saved)
        room.apply_client_edit(0, Delta([{"insert": "X"}]))
        room.apply_client_edit(1, Delta([{"retain": 1}, {"insert": "Y"}]))
        assert saved == []                      # ещё не сохраняли
        await asyncio.sleep(0.2)
        assert len(saved) == 1                  # две правки — одно сохранение
        assert json.loads(saved[0][1]) == [{"insert": "XYHello\n"}]
    run(scenario())


def test_release_last_user_flushes_and_drops_room():
    async def scenario():
        saved = []
        room = make_room(saved=saved)
        room_mod.ROOMS[1] = room
        cid = room.add_user("chan", "alice")
        room.apply_client_edit(0, Delta([{"insert": "Z"}]))
        await room_mod.release_room(room, cid)
        assert 1 not in room_mod.ROOMS
        assert json.loads(saved[-1][1]) == [{"insert": "ZHello\n"}]
    run(scenario())


def test_release_keeps_room_if_others_remain():
    async def scenario():
        room = make_room()
        room_mod.ROOMS[1] = room
        a = room.add_user("c1", "alice")
        room.add_user("c2", "bob")
        await room_mod.release_room(room, a)
        assert room_mod.ROOMS.get(1) is room
        assert [u["name"] for u in room.user_list()] == ["bob"]
        room_mod.ROOMS.pop(1)
    run(scenario())


def test_failed_save_keeps_dirty_flag():
    async def scenario():
        async def broken(doc_id, content):
            raise RuntimeError("db down")
        room = Room(1, Delta([{"insert": "a\n"}]), broken)
        room.apply_client_edit(0, Delta([{"insert": "b"}]))
        room.cancel_pending_save()
        with pytest.raises(RuntimeError):
            await room.flush()
        assert room._dirty is True
    run(scenario())


# ---------------------------------------------------------------- симуляция протокола
class SimClient:
    """Python-копия клиентского state machine из editor.html."""

    def __init__(self, room):
        self.doc = Delta(room.doc.to_json())
        self.rev = room.rev
        self.awaiting = None
        self.buffer = None
        self.inbox = deque()
        self.outbox = deque()

    def local_edit(self, rng):
        d = rand_delta(rng, self.doc.length())
        if not d.ops:
            return
        self.doc = self.doc.compose(d)
        if self.awaiting is None:
            self.awaiting = d
            self.outbox.append((self.rev, d))
        else:
            self.buffer = self.buffer.compose(d) if self.buffer else d

    def receive(self):
        kind, rev, d = self.inbox.popleft()
        if kind == "ack":
            self.rev = rev
            self.awaiting = None
            if self.buffer:
                self.awaiting, self.buffer = self.buffer, None
                self.outbox.append((self.rev, self.awaiting))
            return
        if rev <= self.rev:
            return
        self.rev = rev
        if self.awaiting:
            d1 = self.awaiting.transform(d, False)
            self.awaiting = d.transform(self.awaiting, True)
            d = d1
        if self.buffer:
            d2 = self.buffer.transform(d, False)
            self.buffer = d.transform(self.buffer, True)
            d = d2
        self.doc = self.doc.compose(d)


@pytest.mark.parametrize("seed", range(40))
def test_many_clients_converge(seed):
    async def scenario():
        rng = random.Random(seed)
        room = make_room("Привет, мир 😀\n")
        clients = [SimClient(room) for _ in range(rng.randint(2, 4))]

        def pending():
            return any(c.inbox or c.outbox for c in clients)

        for _ in range(150):
            action = rng.choice(["edit", "edit", "server", "receive"])
            if action == "edit":
                rng.choice(clients).local_edit(rng)
            elif action == "server":
                senders = [c for c in clients if c.outbox]
                if senders:
                    sender = rng.choice(senders)
                    rev, delta = sender.outbox.popleft()
                    new_rev, transformed = room.apply_client_edit(rev, delta)
                    for c in clients:
                        c.inbox.append(("ack" if c is sender else "edit", new_rev, transformed))
            else:
                ready = [c for c in clients if c.inbox]
                if ready:
                    rng.choice(ready).receive()
        while pending():                          # доставляем всё оставшееся
            for c in clients:
                if c.outbox:
                    rev, delta = c.outbox.popleft()
                    new_rev, transformed = room.apply_client_edit(rev, delta)
                    for o in clients:
                        o.inbox.append(("ack" if o is c else "edit", new_rev, transformed))
            for c in clients:
                while c.inbox:
                    c.receive()
        room.cancel_pending_save()
        for c in clients:
            assert canon(c.doc) == canon(room.doc)
    run(scenario())
