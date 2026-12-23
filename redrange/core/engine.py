"""Motorun kalbi — her (hedef, vektor) icin ayni kucuk durum makinesi.

    PENDING ──foothold gorundu──> UP
       UP   ──foothold dustu────> DOWN            [GECICI puan]
      DOWN  ──zafiyet hala acik─> UP              (sadece yuzey temizligi)
      DOWN  ──zafiyet kapandi───> REMEDIATED      [KALICI puan]
  REMEDIATED ─zafiyet geri acildi> UP             [REGRESSION]

Kritik ayrinti: KALICI puan, foothold dustugu ANDA verilemez — cunku o anda
"portu mu kapatti, aciklari mi kapatti" ayirt edilemez. Ancak bir sonraki
tik'te zafiyet probu BASARISIZ olunca verilir. Bu gecikme bilerek boyledir.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from core.events import EventSink
from core.models import Event, EventType, Target, VectorState
from core.vectors import AttackVector


@dataclass
class VectorRuntime:
    state: VectorState = VectorState.PENDING
    last_change: float = field(default_factory=time.time)
    temporary_points: int = 0   # kac kez foothold dusuruldu
    permanent_points: int = 0   # kac kez zafiyet kapatildi
    last_error: str = ""
    reachable: bool = True
    absent_since: float | None = None  # yoklugun kesintisiz goruldugu ilk an


def tick_vector(vector: AttackVector, target: Target, rt: VectorRuntime,
                confirm_seconds: float = 0.0) -> EventType | None:
    """Tek bir tik. Durumu ilerletir, olan biteni EventType olarak dondurur.

    Savunana puan yazan iki gecis (UP->DOWN, DOWN->REMEDIATED) bir seyin
    YOKLUGUNA dayanir. Kapali bir makinede de her sey "yok"tur; bu yuzden:
      * makine cevap vermiyorsa durum dondurulur, puan olayi uretilmez;
      * yokluk confirm_seconds boyunca kesintisiz gorulmelidir. Makine kapanirken
        ya da acilirken cekirdek kisa sure cevap verir ama servisler ayakta degildir.
    """
    st = rt.state
    alive = vector.is_foothold_alive(target)
    vuln_open = (st in (VectorState.DOWN, VectorState.REMEDIATED)
                 and vector.attempt_exploit(target))

    # Olumlu bir cevap makinenin ayakta oldugunu zaten kanitlar.
    reachable = alive or vuln_open or vector.host_reachable(target)
    if reachable != rt.reachable:
        rt.reachable = reachable
        rt.absent_since = None
        return EventType.HOST_REACHABLE if reachable else EventType.HOST_UNREACHABLE
    if not reachable:
        return None

    if st == VectorState.PENDING:
        if alive:
            _to(rt, VectorState.UP)
            return EventType.FOOTHOLD_ESTABLISHED
        return None

    if st == VectorState.UP:
        if alive:
            rt.absent_since = None
            return None
        if not _absence_confirmed(rt, confirm_seconds):
            return None
        _to(rt, VectorState.DOWN)
        rt.temporary_points += 1
        return EventType.FOOTHOLD_DOWN

    if st == VectorState.DOWN:
        # Kritik catal: zafiyet hala acik mi?
        if vuln_open:
            rt.absent_since = None
            if alive:
                vector.establish_foothold(target)
                _to(rt, VectorState.UP)
                return EventType.FOOTHOLD_ESTABLISHED
            return None                      # acik ama foothold henuz donmedi
        if not _absence_confirmed(rt, confirm_seconds):
            return None
        _to(rt, VectorState.REMEDIATED)
        rt.permanent_points += 1
        return EventType.REMEDIATED

    if st == VectorState.REMEDIATED:
        # Duzeltme geri alindi mi?
        if vuln_open:
            _to(rt, VectorState.UP if alive else VectorState.DOWN)
            rt.permanent_points = max(0, rt.permanent_points - 1)
            return EventType.REGRESSION
        return None

    return None


def _absence_confirmed(rt: VectorRuntime, confirm_seconds: float) -> bool:
    now = time.monotonic()                   # saat ayari degisse de sure bozulmaz
    if rt.absent_since is None:
        rt.absent_since = now
    return now - rt.absent_since >= confirm_seconds


def _to(rt: VectorRuntime, new_state: VectorState) -> None:
    rt.state = new_state
    rt.last_change = time.time()
    rt.absent_since = None


@dataclass
class Job:
    target: Target
    vector: AttackVector
    runtime: VectorRuntime = field(default_factory=VectorRuntime)


class Engine:
    """Arka planda donen servis. Arayuzden TAMAMEN bagimsizdir."""

    def __init__(self, jobs: list[Job], sink: EventSink,
                 tick_seconds: float = 3.0, confirm_seconds: float = 0.0) -> None:
        self.jobs = jobs
        self.sink = sink
        self.tick_seconds = tick_seconds
        self.confirm_seconds = confirm_seconds
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.ticks = 0

    def restore(self, events: list[dict]) -> int:
        """Durumu olay akisindan geri kurar; yeniden baslatmada puan kaybolmaz.

        Ayri bir durum dosyasi yok: akis tek dogruluk kaynagidir, ikisi birbirinden
        kopamaz. Doner: gecmisi bulunan vektor sayisi.
        """
        by_key = {(j.target.machine_id, j.vector.id): j.runtime for j in self.jobs}
        seen = set()
        for ev in events:
            key = (ev.get("machine_id"), ev.get("vector_id"))
            rt = by_key.get(key)
            if rt is None:
                continue
            seen.add(key)
            et = ev.get("event_type")
            if et in ("host_unreachable", "host_reachable"):
                rt.reachable = et == "host_reachable"
                continue
            if et == "foothold_established":
                rt.state = VectorState.UP
            elif et == "foothold_down":
                rt.state = VectorState.DOWN
                rt.temporary_points += 1
            elif et == "remediated":
                rt.state = VectorState.REMEDIATED
                rt.permanent_points += 1
            elif et == "regression":
                # UP mi DOWN mi akista yazmaz; DOWN guvenli secim, foothold
                # canliysa ilk tik UP'a tasir.
                rt.state = VectorState.DOWN
                rt.permanent_points = max(0, rt.permanent_points - 1)
            else:
                continue
            rt.last_change = float(ev.get("ts") or rt.last_change)
        return len(seen)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def _loop(self) -> None:
        while self._running:
            self.tick_once()
            # tick_seconds boyunca uyu ama stop()'a hizli cevap ver
            slept = 0.0
            while self._running and slept < self.tick_seconds:
                time.sleep(0.2)
                slept += 0.2

    def tick_once(self) -> None:
        # Kilit tum tik'i kapsar: ayni vektor iki kez ilerletilemez.
        # Paralel: cevap vermeyen bir makine digerlerinin olcumunu geciktirmesin.
        with self._lock:
            self.ticks += 1
            if not self.jobs:
                return
            with ThreadPoolExecutor(max_workers=min(32, len(self.jobs))) as pool:
                list(pool.map(self._tick_job, self.jobs))

    def _tick_job(self, job: Job) -> None:
        try:
            et = tick_vector(job.vector, job.target, job.runtime, self.confirm_seconds)
            job.runtime.last_error = ""
        except Exception as exc:                          # ag hatasi vb.
            job.runtime.last_error = f"{type(exc).__name__}: {exc}"
            self._emit(job, EventType.PROBE_ERROR, job.runtime.last_error)
            return
        if et is None:
            return
        try:
            detail = job.vector.detail_for(job.target)
        except Exception:
            detail = ""
        self._emit(job, et, detail)

    def _emit(self, job: Job, event_type: EventType, detail: str) -> None:
        self.sink.emit(Event(
            machine_id=job.target.machine_id,
            user_id=job.target.user_id,
            vector_id=job.vector.id,
            vector_type=job.vector.vector_type,
            event_type=event_type,
            detail=detail,
        ))

    def snapshot(self) -> list[dict]:
        """GUI'nin okudugu anlik durum tablosu."""
        rows = []
        for job in self.jobs:
            rt = job.runtime
            rows.append({
                "machine_id": job.target.machine_id,
                "user_id": job.target.user_id,
                "host": job.target.host,
                "vector_id": job.vector.id,
                "vector_type": job.vector.vector_type.value,
                "state": rt.state.value,
                "since": round(time.time() - rt.last_change),
                "temporary": rt.temporary_points,
                "permanent": rt.permanent_points,
                "error": rt.last_error,
                "reachable": rt.reachable,
            })
        return rows
