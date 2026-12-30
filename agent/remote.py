"""Her yerden erişim: Cloudflare hızlı tüneli (hesap gerekmez) + adresin ntfy.sh ile telefona duyurulması.

Güvenlik: tünel ayrı bir yerel kapıya açılır; oradan gelen her istek eşleştirme sırrından türetilen
256 bit belirteci taşımalıdır. Duyuru aynı sırla imzalanır; telefon imzasız adrese bağlanmaz.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import uvicorn

IS_WIN = os.name == "nt"
CF_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
NTFY = "https://ntfy.sh/"
URL_RE = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
DOH = ("https://1.1.1.1/dns-query?type=A&name=", "https://8.8.8.8/resolve?type=A&name=")
HEARTBEAT = 1800         # adres duyurusu tazeleme (ntfy günlük sınırı 250 ileti)
UNVERIFIED_LIMIT = 1800  # hızlı tünel adresi DNS'e geç yazılıyor (ölçülen 9-17 dk)
NO_WINDOW = 0x08000000 if IS_WIN else 0
SITE = "https://celal84.github.io/WIFI-Komuta/"


def new_secret() -> str:
    return secrets.token_urlsafe(24)


def derive(secret: str, purpose: str) -> str:
    return hashlib.sha256(f"wifi-komuta:{purpose}:{secret}".encode()).hexdigest()


def topic(secret: str) -> str:
    return "wk-" + derive(secret, "konu")[:32]


def sign(secret: str, url: str, ts: int) -> str:
    return hmac.new(derive(secret, "imza").encode(), f"{url}|{ts}".encode(), hashlib.sha256).hexdigest()


def announcement(secret: str, url: str, version: str, ts: int) -> dict:
    return {"u": url, "t": ts, "v": version, "s": sign(secret, url, ts)}


class RemoteGate:
    """Tünel kapısı: isteği 'uzak' işaretler (yerel sayılmaz); yalnızca /api/ sunulur."""

    def __init__(self, app, token):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return None
        given = next((v for k, v in scope["headers"] if k == b"x-pair-token"), b"")
        ok = hmac.compare_digest(given, self.token().encode())
        return await self.app({**scope, "wk_remote": True, "wk_auth": ok}, receive, send)


class Remote:
    def __init__(self, app, data_dir: Path, version: str, secret):
        self.exe, self.version, self.secret = data_dir / "cloudflared.exe", version, secret
        self.gate = RemoteGate(app, lambda: derive(secret(), "erisim"))
        self.status, self.ready, self.url = "Kapalı", False, None
        self.running, self.port = False, 0
        self.keep_awake = True
        self._proc = None
        self._gen = 0
        self._published = 0.0
        self._server = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ aç / kapat
    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self.running = True
            self._gen += 1
            gen = self._gen
        if not self._server:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
            self._server = uvicorn.Server(uvicorn.Config(self.gate, log_level="warning", lifespan="off"))
            threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True).start()
        threading.Thread(target=self._run, args=(gen,), daemon=True).start()
        threading.Thread(target=self._awake, args=(gen,), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self.running, self.ready, self.url, self.status = False, False, None, "Kapalı"
            self._gen += 1
        self._kill()

    def restart(self) -> None:
        self.stop()
        self.start()

    def _kill(self) -> None:
        if self._proc:
            try:
                self._proc.kill()
            except OSError:
                pass

    def info(self) -> dict:
        return {"enabled": self.running, "ready": self.ready, "status": self.status, "keep_awake": self.keep_awake,
                "on_battery": on_battery()}

    # ------------------------------------------------------------ cloudflared
    def _ensure_exe(self) -> bool:
        if self.exe.exists():
            return True
        found = shutil.which("cloudflared") if IS_WIN else None
        tmp = self.exe.with_suffix(".part")
        self.status = "Tünel aracı indiriliyor"
        try:
            if found:
                shutil.copyfile(found, tmp)
            else:
                with urllib.request.urlopen(CF_URL, timeout=60) as r, open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f)
            if not signed_by_cloudflare(tmp):
                tmp.unlink()
                self.status = "Tünel aracının imzası doğrulanamadı"
                return False
            tmp.replace(self.exe)
            return True
        except OSError as e:
            self.status = f"Tünel aracı indirilemedi: {e}"
            return False

    def _run(self, gen: int) -> None:
        wait = 10
        while self._gen == gen:
            if not self._ensure_exe():
                time.sleep(60)
                continue
            self.status, self.ready, self.url = "Tünel açılıyor", False, None
            began, err, opened = time.time(), "", False
            try:
                p = self._proc = subprocess.Popen(
                    [str(self.exe), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{self.port}"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="ignore",
                    creationflags=NO_WINDOW)
                if self._gen != gen:  # tam açılırken kapatıldı
                    p.kill()
                bind_to_job(p)
                for line in p.stdout:
                    if " ERR " in line:
                        err = line.split(" ERR ", 1)[1].strip()[:160]
                    m = URL_RE.search(line)
                    opened = opened or bool(m)
                    if m and not self.url and self._gen == gen:
                        self.url = m.group(0)
                        threading.Thread(target=self._monitor, args=(self.url, gen), daemon=True).start()
                p.wait()
            except OSError as e:
                err = str(e)
            if self._gen == gen:
                # Hiç açılamıyorsa bekleme katlanır (en çok 10 dk); Cloudflare'i boş yere yormaz
                wait = 10 if opened and time.time() - began > 60 else min(wait * 2, 600)
                self.status = "Tünel koptu, yeniden açılıyor" if opened else f"Tünel açılamadı, {wait} saniye sonra yeniden denenecek"
                self.ready, self.url = False, None
                if err:
                    print(f"  Tünel hatası: {err}", flush=True)
                time.sleep(wait)

    def _reachable(self, url: str) -> bool | None:
        """True: açık, False: bozuk/henüz yok, None: internet yok ya da karar verilemedi."""
        try:
            urllib.request.urlopen(url + "/api/health", timeout=10)
            return True
        except urllib.error.HTTPError as e:
            return e.code == 401  # belirteçsiz istek reddedildi: kapı çalışıyor
        except OSError:
            host = urllib.parse.urlsplit(url).hostname
            for d in DOH:  # yalnızca bu bilgisayarın DNS'i gecikmiş olabilir
                try:
                    req = urllib.request.Request(d + host, headers={"Accept": "application/dns-json"})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        return bool(json.loads(r.read()).get("Answer"))
                except (OSError, ValueError):
                    continue
            return None

    def _monitor(self, url: str, gen: int) -> None:
        self.status = "Adres yayılıyor, 20 dakikaya kadar sürebilir"
        started, fails, last = time.time(), 0, 0.0
        while self.url == url and self._gen == gen:
            ok = self._reachable(url)
            if self.url != url or self._gen != gen:
                return
            if ok:
                fails = 0
                if not self.ready:
                    self.ready, self.status = True, "Hazır"
                    last = 0
            elif ok is False:
                fails += 1
                if (self.ready and fails >= 3) or (not self.ready and time.time() - started > UNVERIFIED_LIMIT):
                    self._kill()  # _run yeni adres alır
                    return
            if time.time() - last > HEARTBEAT:  # başarısız duyuru 5 dk sonra yinelenir
                last = time.time() if self.publish(url) else time.time() - HEARTBEAT + 300
            time.sleep(60 if self.ready else 15)

    def publish(self, url: str) -> bool:
        s = self.secret()
        body = json.dumps(announcement(s, url, self.version, int(time.time()))).encode()
        try:
            req = urllib.request.Request(NTFY + topic(s), data=body, method="POST", headers={"Priority": "1"})
            urllib.request.urlopen(req, timeout=15).read()
            return True
        except OSError as e:
            print(f"  Adres duyurulamadı: {e}", flush=True)
            return False

    # ------------------------------------------------------------ uyanık tutma
    def _awake(self, gen: int) -> None:
        """Erişim açıkken ve prize takılıyken Windows'un kendiliğinden uyumasını önler (ekran kapanabilir)."""
        if not IS_WIN:
            return
        while self._gen == gen:
            on = self.keep_awake and not on_battery()
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (1 if on else 0))
            time.sleep(30)
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


def on_battery() -> bool:
    if not IS_WIN:
        return False
    buf = (ctypes.c_ubyte * 12)()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(buf)) and buf[0] == 0


def signed_by_cloudflare(path: Path) -> bool:
    if not IS_WIN:
        return True
    code = ("$s=Get-AuthenticodeSignature -LiteralPath $env:WK_FILE;"
            "if($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'O=\"Cloudflare, Inc\\.\"'){'EVET'}")
    # Get-AuthenticodeSignature yalnızca .exe uzantısında imzaya bakar
    exe = path.with_name("denetim.exe")
    path.replace(exe)
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", code], capture_output=True, timeout=60,
                             env={**os.environ, "WK_FILE": str(exe)}, creationflags=NO_WINDOW).stdout
        return b"EVET" in out
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        exe.replace(path)


_job = None


def bind_to_job(proc) -> None:
    """Program nasıl kapanırsa kapansın cloudflared arkada kalmasın (Windows iş nesnesi)."""
    global _job
    if not IS_WIN:
        return
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    if _job is None:
        _job = k.CreateJobObjectW(None, None)
        info = (ctypes.c_ubyte * (144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112))()
        info[17] = 0x20  # LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)
        k.SetInformationJobObject(_job, 9, info, len(info))
    k.AssignProcessToJobObject(_job, int(proc._handle))
