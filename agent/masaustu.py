"""Windows programı (AgKontrol.exe): kendi penceresi olan masaüstü uygulaması.

  (seçeneksiz)   pencereyi açar, gerekirse arka plan programını başlatır
  --arka-plan    yalnızca arka plan programı (Windows açılışı)
  --durdur       pencereyi ve arka plan programını kapatır (kurulum/güncelleme kullanır)
  --kaldir       --durdur + Windows ile başlatma kaydını siler (kaldırma kullanır)
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import winutil  # noqa: E402
from yollar import DATA, FROZEN, ROOT  # noqa: E402

TITLE = "Ağ Kontrol Merkezi"
PORT = int(os.environ.get("EX20V_PORT", "8080"))
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
OLD_FILES = ("config.json", "ex20v.db", "manuf.txt", "cloudflared.exe")

WAITING = """<!doctype html><meta charset="utf-8"><style>body{font:16px 'Segoe UI',sans-serif;display:grid;
place-items:center;height:90vh;color:#475569;background:#f4f6fb;text-align:center;padding:0 24px}</style><div>%s</div>"""


def _http(path: str, post: bool = False) -> dict | None:
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method="POST" if post else "GET")
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def stop_server() -> bool:
    if not _http("/api/health"):
        return True
    _http("/api/shutdown", post=True)
    for _ in range(30):
        time.sleep(0.3)
        if not _http("/api/health"):
            time.sleep(0.7)  # süreç dosyalarını bıraksın
            return True
    return False


def old_data_dir(command: str) -> Path | None:
    """baslat.bat kurulumunun veri klasörü (Windows açılış kaydından bulunur)."""
    m = re.search(r'"([^"]+)[\\/]server\.py"', command or "")
    d = Path(m.group(1)) / "data" if m else None
    return d if d and (d / "config.json").exists() else None


def migrate(source: Path | None, target: Path) -> bool:
    """Eski kurulumun kayıtlarını bir kez kopyalar; eskisi yerinde kalır."""
    if not source or (target / "config.json").exists():
        return False
    # config.json en son: yarıda kalırsa bir sonraki açılışta yeniden denensin
    for name in sorted(OLD_FILES, key=lambda n: n == "config.json"):
        if (source / name).exists():
            shutil.copy2(source / name, target / name)
    return True


def run_server() -> None:
    if FROZEN and not (DATA / "config.json").exists():
        source = old_data_dir(winutil.run_value())
        if source and stop_server():
            migrate(source, DATA)
    import server
    server.main()


def spawn_server() -> None:
    cmd = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve())]
    subprocess.Popen([*cmd, "--arka-plan"], creationflags=0x00000008 | 0x00000200, close_fds=True,
                     cwd=str(DATA), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _user32():
    u = ctypes.WinDLL("user32")
    u.FindWindowW.restype = ctypes.c_void_p
    u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    for f in (u.ShowWindow, u.SetForegroundWindow, u.PostMessageW):
        f.argtypes = None
    return u


def show_existing() -> bool:
    u = _user32()
    h = u.FindWindowW(None, TITLE)
    if not h:
        return False
    u.ShowWindow(ctypes.c_void_p(h), 9)  # SW_RESTORE
    u.SetForegroundWindow(ctypes.c_void_p(h))
    return True


def close_window() -> None:
    u = _user32()
    for _ in range(20):
        h = u.FindWindowW(None, TITLE)
        if not h:
            return
        u.PostMessageW(ctypes.c_void_p(h), 0x0010, None, None)  # WM_CLOSE
        time.sleep(0.3)


def open_window() -> None:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    mutex = k.CreateMutexW(None, False, "AgKontrolMerkeziPencere")  # noqa: F841 — süreç boyunca tutulur
    if ctypes.get_last_error() == 183:  # zaten açık: onu öne getir
        for _ in range(10):
            if show_existing():
                return
            time.sleep(0.5)
        return
    ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID("Celal84.AgKontrolMerkezi")
    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True
    win = webview.create_window(TITLE, html=WAITING % "Ağ Kontrol Merkezi açılıyor…", width=520,
                                height=min(900, _user32().GetSystemMetrics(1) - 90),
                                min_size=(380, 560), text_select=True)

    def boot() -> None:
        if (_http("/api/health") or {}).get("version") != VERSION:
            spawn_server()
        for _ in range(90):
            if (_http("/api/health") or {}).get("version") == VERSION:
                win.load_url(f"http://localhost:{PORT}/")
                return
            time.sleep(0.5)
        win.load_html(WAITING % ("Program başlatılamadı.<br><br>Bilgisayarı yeniden başlatıp bir kez daha deneyin. "
                                 f"Düzelmezse {PORT} numaralı bağlantı noktasını başka bir program kullanıyor olabilir."
                                 f"<br><br><small>Ayrıntı: {DATA / 'ajan.log'}</small>"))

    webview.start(boot, private_mode=False, storage_path=str(DATA / "pencere"))


def main() -> None:
    if "--arka-plan" in sys.argv:
        run_server()
    elif "--durdur" in sys.argv or "--kaldir" in sys.argv:
        if "--kaldir" in sys.argv:
            winutil.set_autostart(False)
        close_window()
        sys.exit(0 if stop_server() else 1)
    else:
        open_window()


if __name__ == "__main__":
    main()
