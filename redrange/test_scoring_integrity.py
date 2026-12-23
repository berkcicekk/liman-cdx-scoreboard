#!/usr/bin/env python3
"""Puanin haksiz kazanilmasini ve kaybolmasini engelleyen kurallarin testi.

Ag ve veritabani gerektirmez.  Calistir:  python test_scoring_integrity.py
"""
from __future__ import annotations

import socket
import sys
import tempfile
import time
from pathlib import Path

import bridge_cenk as bridge
from core.engine import Engine, Job, VectorRuntime, tick_vector
from core.events import EventSink, read_events, read_from
from core.models import EventType as E, Target, VectorState as S
from core.probes import PortState, host_reachable, port_state
from core.vectors import ScriptedVector

T = Target("BT-1", "o1", "203.0.113.1", 8081, 4444)
fail = 0


def check(label, got, want):
    global fail
    good = got == want
    fail += not good
    print(f"  [{'OK' if good else 'FAIL'}] {label}" + ("" if good else f": beklenen={want!r} gelen={got!r}"))


def up():
    v, rt = ScriptedVector("port-BT-1"), VectorRuntime()
    tick_vector(v, T, rt)
    return v, rt


def test_probe():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); s.listen(); port = s.getsockname()[1]
        check("dinleyen port", port_state("127.0.0.1", port), PortState.OPEN)
    check("kapali port", port_state("127.0.0.1", port), PortState.CLOSED)
    check("kapali port makineyi ayakta sayar", host_reachable("127.0.0.1", [port]), True)
    check("cozulemeyen host", host_reachable("yok.invalid", [port]), False)


def test_power_off():
    v, rt = up()
    v.foothold_alive = v.can_exploit = v.reachable = False
    check("makine kapali: puan yok, bir uyari", [tick_vector(v, T, rt) for _ in range(4)],
          [E.HOST_UNREACHABLE, None, None, None])
    check("durum donduruldu", rt.state, S.UP)
    v.foothold_alive = v.can_exploit = v.reachable = True
    check("geri geldi", [tick_vector(v, T, rt) for _ in range(2)], [E.HOST_REACHABLE, None])


def test_confirm():
    v, rt = up()
    v.foothold_alive = v.can_exploit = False
    check("kapanirken gecici sessizlik puan degil", tick_vector(v, T, rt, 0.2), None)
    v.reachable = False
    tick_vector(v, T, rt, 0.2); time.sleep(0.25)
    v.reachable = True
    check("geri gelis", tick_vector(v, T, rt, 0.2), E.HOST_REACHABLE)
    check("sayac sifirdan baslar", tick_vector(v, T, rt, 0.2), None)
    time.sleep(0.25)
    check("sure dolunca gecici puan", tick_vector(v, T, rt, 0.2), E.FOOTHOLD_DOWN)
    check("kalici puan ayrica bekler", tick_vector(v, T, rt, 0.2), None)
    time.sleep(0.25)
    check("sure dolunca kalici puan", tick_vector(v, T, rt, 0.2), E.REMEDIATED)


def test_restart(tmp):
    path = str(tmp / "restart.jsonl")
    v = ScriptedVector("port-BT-1")

    def fresh():
        e = Engine([Job(T, v)], EventSink(path)); e.restore(read_events(path)); return e

    fresh().tick_once()
    v.foothold_alive = False
    fresh().tick_once()
    v.can_exploit = False
    e = fresh()
    check("DOWN geri yuklendi", e.jobs[0].runtime.state, S.DOWN)
    e.tick_once()
    e = fresh(); e.tick_once()
    check("kalici puan bir kez", [r["event_type"] for r in read_events(path)],
          ["foothold_established", "foothold_down", "remediated"])
    v.can_exploit = True
    fresh().tick_once()
    check("regression restart sonrasi da yakalanir", read_events(path)[-1]["event_type"], "regression")


class DB:
    """UNIQUE(request_id) davranisli sahte Cenk."""
    def __init__(self): self.rows, self.down = {}, False

    def insert(self, inj):
        if self.down:
            raise ConnectionError("db yok")
        if inj.team_id == 999:
            raise bridge.RecordRejected("FK")
        if inj.request_id in self.rows:
            return False
        self.rows[inj.request_id] = inj.points
        return True


def test_bridge(tmp):
    path = str(tmp / "bridge.jsonl")
    m = bridge.BridgeMap("s", "a", {"BT-1": 1}, {"foothold_down": 5, "remediated": 25, "regression": 25}, {})
    db, sink, v = DB(), EventSink(path), ScriptedVector("port-BT-1")
    engine = Engine([Job(T, v)], sink)
    engine.tick_once()
    for _ in range(10):
        v.foothold_alive = False; engine.tick_once()
        v.foothold_alive = True; engine.tick_once()
    db.down = True
    n, off, err = bridge.drain(path, 0, m, db)
    check("DB kapali: hata bildirilir, yazilmaz", (n, type(err)), (0, ConnectionError))
    db.down = False
    n, off, err = bridge.drain(path, off, m, db)
    check("DB donunce kayip yok; 10 ac-kapa tek +5", (sum(db.rows.values()), err), (5.0, None))
    m2 = bridge.BridgeMap("s", "a", {"BT-1": 1}, m.points, {}, "tatbikat-2")
    bridge.drain(path, 0, m2, db)
    check("yeni exercise_id yeniden puanlar", sum(db.rows.values()), 10.0)

    # reddedilen kayit akisi durdurmaz ve kaybolmaz
    failed, before = str(tmp / "failed"), sum(db.rows.values())
    bad = {"event_id": "a" * 32, "machine_id": "BT-7", "vector_id": "port-BT-7", "event_type": "remediated"}
    good = dict(bad, event_id="b" * 32, machine_id="BT-1")
    bridge.process_rows([bad, good], m, db, lambda ev, why: bridge._append_failed(failed, ev, why))
    check("sonraki kayit islendi", sum(db.rows.values()) - before, 25.0)
    m.teams["BT-7"] = 999
    check("hala reddediliyor", bridge.replay_failed(failed, m, db), (0, 1))
    m.teams["BT-7"] = 7
    check("harita duzeltilince geri kazanilir", bridge.replay_failed(failed, m, db), (1, 0))


def test_partial_line(tmp):
    path = tmp / "partial.jsonl"
    path.write_bytes(b'{"a":1}\n{"b":')
    rows, off = read_from(str(path), 0)
    check("yarim satir tuketilmez", ([r for r, _ in rows], off), ([{"a": 1}], 8))
    with path.open("ab") as f:
        f.write(b'2}\n{"c"')
    check("tamamlaninca okunur", [r for r, _ in read_from(str(path), off)[0]], [{"b": 2}])
    Engine([Job(T, ScriptedVector("x"))], EventSink(str(path))).tick_once()
    check("yeni olay yarim satira yapismaz", read_events(str(path))[-1].get("event_type"), "foothold_established")


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        test_probe(); test_power_off(); test_confirm()
        test_restart(Path(d)); test_bridge(Path(d)); test_partial_line(Path(d))
    print(f"\nSonuc: {'BASARILI' if not fail else str(fail) + ' FAIL'}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
