"""Ağ Nöbetçisi: bağlantıyı ve ağa giren cihazları arka planda izler.

- Kesinti: internet yanıt vermeyince kısa aralıkla yeniden denenir; art arda CONFIRM kez
  başarısızsa kaydedilir. Modem yanıt veriyorsa sorun hattadır, vermiyorsa modem/Wi-Fi tarafındadır.
- Nöbet aralıkları: bilgisayar uyur ya da kapanırsa o süre "izlenmedi" sayılır, kesinti yazılmaz.
"""
from __future__ import annotations

import concurrent.futures as cf
import socket
import sqlite3
import threading
import time
from typing import Callable

TICK = 15           # normal denetim aralığı (sn)
RETRY = 4           # sorun şüphesinde aralık (sn)
CONFIRM = 3         # kesinti saymak için art arda başarısız deneme
GAP = 90            # iki denetim arası bundan uzunsa bilgisayar uyumuş/kapanmıştır
WAKE_GRACE = 60     # uyanınca/açılınca Wi-Fi bağlanana kadar kesinti yazma (sn)
SCAN_EVERY = 300    # cihaz taraması aralığı (sn)
LEARN = 24 * 3600   # ilk gün evdeki cihazlar öğrenilir, bildirim çıkmaz
NOTIFY_MIN = 60     # bundan kısa kesinti yalnızca kaydedilir (sn)
KEEP = 90 * 86400   # kayıt saklama süresi
TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, start REAL, last REAL);
CREATE TABLE IF NOT EXISTS outages(
    id INTEGER PRIMARY KEY AUTOINCREMENT, start REAL, end REAL, cause TEXT, cut INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS watch_meta(key TEXT PRIMARY KEY, value REAL);
"""


def _tcp(addr: tuple[str, int], timeout: float = 2.5) -> bool:
    try:
        with socket.create_connection(addr, timeout=timeout):
            return True
    except OSError:
        return False


def internet_up() -> bool:
    """Üç bağımsız adresten biri bile yanıt verirse internet vardır (DNS'e bağlı değildir)."""
    with cf.ThreadPoolExecutor(max_workers=len(TARGETS)) as ex:
        return any(list(ex.map(_tcp, TARGETS)))


class Watcher:
    def __init__(self, connect: Callable[[], sqlite3.Connection], modem_up: Callable[[], bool],
                 scan: Callable[[], None], net_up: Callable[[], bool] = internet_up,
                 notify: Callable[[str, str], None] = lambda t, b: None, clock: Callable[[], float] = time.time,
                 on_outage: Callable[[str], None] = lambda cause: None):
        self.on_outage = on_outage
        self.connect, self.modem_up, self.scan = connect, modem_up, scan
        self.net_up, self.notify, self.clock = net_up, notify, clock
        self.state = "bekliyor"  # bekliyor | var | supheli | kesik
        self.session = self.outage = None
        self.last_tick = self.grace_until = self.first_fail = self.last_scan = 0.0
        self.fails = 0
        self.causes: list[str] = []
        self._stop = threading.Event()
        with self._db() as con:
            con.executescript(SCHEMA)
            con.execute("INSERT OR IGNORE INTO watch_meta VALUES('first_start', ?)", (clock(),))
            # Önceki çalışmadan açık kalan kesinti: son nöbet anında kesilmiş sayılır.
            last = con.execute("SELECT MAX(last) FROM watch_sessions").fetchone()[0]
            con.execute("UPDATE outages SET end=MAX(start, COALESCE(?, start)), cut=1 WHERE end IS NULL", (last,))
            con.execute("DELETE FROM outages WHERE start < ?", (clock() - KEEP,))
            con.execute("DELETE FROM watch_sessions WHERE last < ?", (clock() - KEEP,))

    def _db(self):
        return _Closing(self.connect())

    # ------------------------------------------------------------ denetim
    def tick(self) -> float:
        """Tek denetim yapar; bir sonrakine kadar beklenecek süreyi (sn) döndürür."""
        now = self.clock()
        if self.session is None or not 0 <= now - self.last_tick <= GAP:
            self._new_session(now)
        up = self.net_up()
        modem = True if up else self.modem_up()
        self._beat(now)
        if up:
            if self.outage:
                self._close(now)
            self.fails, self.causes, self.state = 0, [], "var"
            return TICK
        if now < self.grace_until:
            return RETRY
        if not self.outage:
            self.fails += 1
            self.first_fail = now if self.fails == 1 else self.first_fail
            self.causes.append("hat" if modem else "modem")
            if self.fails < CONFIRM:
                self.state = "supheli"
                return RETRY
            cause = "modem" if self.causes.count("modem") * 2 > len(self.causes) else "hat"
            with self._db() as con:
                self.outage = con.execute("INSERT INTO outages(start, cause) VALUES(?,?)", (self.first_fail, cause)).lastrowid
            self.state = "kesik"
            threading.Thread(target=self.on_outage, args=(cause,), daemon=True).start()
        return RETRY

    def _new_session(self, now: float) -> None:
        if self.outage:  # uyku sırasında ne olduğu bilinmiyor
            with self._db() as con:
                con.execute("UPDATE outages SET end=?, cut=1 WHERE id=?", (self.last_tick, self.outage))
        self.outage, self.fails, self.causes, self.state = None, 0, [], "bekliyor"
        self.grace_until = now + WAKE_GRACE
        with self._db() as con:
            self.session = con.execute("INSERT INTO watch_sessions(start, last) VALUES(?,?)", (now, now)).lastrowid

    def _beat(self, now: float) -> None:
        self.last_tick = now
        with self._db() as con:
            con.execute("UPDATE watch_sessions SET last=? WHERE id=?", (now, self.session))

    def _close(self, now: float) -> None:
        with self._db() as con:
            con.execute("UPDATE outages SET end=? WHERE id=?", (now, self.outage))
            r = con.execute("SELECT start, cause FROM outages WHERE id=?", (self.outage,)).fetchone()
        self.outage = None
        where = "internet hattında" if r[1] == "hat" else "modem/Wi-Fi tarafında"
        if now - r[0] >= NOTIFY_MIN:
            self.notify("İnternet geri geldi", f"{duration(now - r[0])} kesildi. Sorun {where} görünüyor.")

    # ------------------------------------------------------------ cihaz bildirimi
    def learning_until(self) -> float:
        with self._db() as con:
            return con.execute("SELECT value FROM watch_meta WHERE key='first_start'").fetchone()[0] + LEARN

    def new_devices(self, devices: list[dict]) -> None:
        if not devices or self.clock() < self.learning_until():
            return
        names = [d.get("hostname") or d.get("vendor") or d.get("ip") or d["mac"] for d in devices]
        title = "Ağınıza yeni cihaz girdi" if len(names) == 1 else f"Ağınıza {len(names)} yeni cihaz girdi"
        self.notify(title, ", ".join(names[:4]) + ". Tanımıyorsanız uygulamadan bakın.")

    # ------------------------------------------------------------ özet
    def report(self, hours: float) -> dict:
        now = self.clock()
        since = now - hours * 3600
        with self._db() as con:
            ses = con.execute("SELECT start, last FROM watch_sessions WHERE last >= ? ORDER BY start", (since,)).fetchall()
            outs = con.execute("SELECT start, end, cause, cut FROM outages WHERE COALESCE(end, ?) >= ? ORDER BY start DESC",
                               (now, since)).fetchall()
        sessions = [[max(s[0], since), s[1]] for s in ses]
        outages = [{"start": max(o[0], since), "end": o[1], "cause": o[2], "cut": bool(o[3])} for o in outs]
        watched = sum(b - a for a, b in sessions)
        down = sum((o["end"] or now) - o["start"] for o in outages)
        return {"now": now, "since": since, "state": self.state, "sessions": sessions, "outages": outages,
                "watched": watched, "down": down, "count": len(outages), "learning_until": self.learning_until()}

    # ------------------------------------------------------------ döngü
    def _scan_loop(self) -> None:
        while not self._stop.wait(20):
            if self.state == "var" and self.clock() - self.last_scan >= SCAN_EVERY:
                self.last_scan = self.clock()
                try:
                    if self.modem_up():  # bilgisayar başka bir ağdaysa tarama yapma
                        self.scan()
                except Exception as e:  # noqa: BLE001
                    print(f"  Nöbetçi taraması yapılamadı: {e}", flush=True)

    def run(self) -> None:
        threading.Thread(target=self._scan_loop, daemon=True).start()
        while True:
            try:
                wait = self.tick()
            except Exception as e:  # noqa: BLE001 — nöbet tek hatayla durmasın
                print(f"  Nöbetçi hatası: {e}", flush=True)
                wait = TICK
            if self._stop.wait(wait):
                return

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


class _Closing:
    """sqlite3 bağlantısını işlem bitince kaydeder ve kapatır."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        return self.con

    def __exit__(self, exc, *_):
        try:
            self.con.rollback() if exc else self.con.commit()
        finally:
            self.con.close()


def duration(sec: float) -> str:
    sec = max(1, int(round(sec)))
    if sec < 60:
        return f"{sec} saniye"
    if sec < 3600:
        return f"{sec // 60} dakika"
    h, m = sec // 3600, sec % 3600 // 60
    return f"{h} saat {m} dakika" if m else f"{h} saat"
