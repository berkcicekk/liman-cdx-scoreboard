"""Event sink — motor ile scorer/GUI arasindaki TEK temas noktasi.

Motor puani bilmez; sadece olgu yazar. Akis append-only JSONL:
her satir bir event. Scorer'i yazan kisi bu dosyayi tail'leyip tuketir,
event_id ile tekrari ayiklar (dedupe).
"""
from __future__ import annotations

import json
import os
import threading
from typing import Iterator

from core.models import Event


class EventSink:
    """Thread-safe, append-only JSONL yazici."""

    def __init__(self, path: str = "events.jsonl") -> None:
        self.path = path
        self._lock = threading.Lock()

    def emit(self, event: Event) -> None:
        line = json.dumps(event.to_dict(), ensure_ascii=False)
        with self._lock:
            with open(self.path, "ab+") as f:
                # Onceki surec yazarken coktuyse yarim satir kalir; yeni olay
                # ona yapisip ikisi birden kaybolmasin.
                if f.seek(0, os.SEEK_END) > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        line = "\n" + line
                f.write((line + "\n").encode("utf-8"))
                f.flush()


def read_events(path: str = "events.jsonl", limit: int | None = None) -> list[dict]:
    """Akisi bastan okur. GUI acilisinda gecmisi doldurmak icin."""
    if not os.path.exists(path):
        return []
    rows: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # yarim yazilmis satiri atla
    if limit is not None:
        rows = rows[-limit:]
    return rows


def read_from(path: str, offset: int) -> tuple[list[tuple[dict, int]], int]:
    """`offset` baytindan sonraki TAMAMLANMIS satirlari okur.

    Doner: ([(event, o satirin bittigi offset)], yeni offset). Tuketici, isledigi
    son olaya kadar ilerleyebilsin diye offset olay basina verilir. Sonu gelmemis
    satir tuketilmez; sonraki okumada tamamlanmis haliyle gelir.
    """
    if not os.path.exists(path):
        return [], offset
    if os.path.getsize(path) < offset:   # dosya silinmis/donmus -> bastan
        offset = 0
    rows: list[tuple[dict, int]] = []
    with open(path, "rb") as f:
        f.seek(offset)
        for raw in f:
            if not raw.endswith(b"\n"):
                break
            offset += len(raw)
            try:
                row = json.loads(raw)
            except ValueError:           # bozuk JSON ya da bozuk UTF-8
                continue
            if isinstance(row, dict):
                rows.append((row, offset))
    return rows, offset


def tail_events(path: str, offset: int) -> tuple[list[dict], int]:
    """read_from'un sade hali. GUI'nin canli takibi icin."""
    rows, offset = read_from(path, offset)
    return [row for row, _ in rows], offset
