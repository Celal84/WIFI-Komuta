"""Windows programının güncellenmesi: GitHub'daki son sürüm ve kurulum dosyası."""
from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from pathlib import Path

API = "https://api.github.com/repos/Celal84/WIFI-Komuta/releases/latest"
ASSET = re.compile(r"^https://github\.com/Celal84/WIFI-Komuta/releases/download/[\w.%-]+/Ag_Kontrol_Merkezi_Kurulum_v[\d.]+\.exe$")


def _tuple(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


def pick(release: dict, current: str) -> dict:
    """GitHub yanıtından sürümü ve (yeniyse) kurulum adresini çıkarır."""
    m = re.search(r"_v(\d+\.\d+\.\d+)$", release.get("tag_name") or "")
    if not m:
        return {"latest": None, "newer": False, "url": None}
    url = next((a["browser_download_url"] for a in release.get("assets") or []
                if ASSET.match(a.get("browser_download_url") or "")), None)
    return {"latest": m.group(1), "newer": bool(url) and _tuple(m.group(1)) > _tuple(current), "url": url}


def _open(url: str, timeout: int):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ag-kontrol"}), timeout=timeout)


def check(current: str) -> dict:
    with _open(API, 10) as r:
        return pick(json.loads(r.read()), current)


def install(url: str, folder: Path) -> None:
    """Kurulumu indirip başlatır; kurulum programı kapatır, yeniler ve yeniden açar."""
    if not ASSET.match(url):
        raise ValueError("Beklenmeyen indirme adresi")
    target = folder / "guncelleme.exe"
    part = folder / "guncelleme.part"
    with _open(url, 60) as r, open(part, "wb") as f:
        size = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 18):
            f.write(chunk)
    if size and part.stat().st_size != size:
        raise OSError("İndirme yarıda kaldı")
    part.replace(target)
    subprocess.Popen([str(target), "/SILENT", "/NORESTART"], creationflags=0x00000008 | 0x00000200, close_fds=True)
