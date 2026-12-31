"""Yardımcı araçlar: cihaz günlüğü, ağdan uyandırma, yerel servis bulma, düzenli hız kaydı, dış bildirim."""
from __future__ import annotations

import concurrent.futures as cf
import csv
import html
import io
import ipaddress
import json
import re
import socket
import ssl
import sqlite3
import statistics
import time
import urllib.request

import netutil
import speed

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, mac TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS speed_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, data TEXT);
"""
KEEP = 90 * 86400
MISSES = 2  # ARP taraması tek seferde cihaz kaçırabilir: iki taramada yoksa "ayrıldı"


def init(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(devices)")}
    for col in ("online", "miss"):
        if col not in have:
            con.execute(f"ALTER TABLE devices ADD COLUMN {col} INTEGER DEFAULT 0")


def event(con, mac: str, kind: str, text: str, now: float | None = None) -> None:
    now = now or time.time()
    con.execute("INSERT INTO events(ts, mac, kind, text) VALUES(?,?,?,?)", (now, mac, kind, text))
    con.execute("DELETE FROM events WHERE ts < ?", (now - KEEP,))


def track(con, found: dict[str, dict], known: dict[str, dict], now: float) -> None:
    """Tarama sonucunu cihaz günlüğüne işler. known: taramadan ÖNCEKİ kayıtlar."""
    for mac, d in found.items():
        k = known.get(mac)
        if k is None:
            event(con, mac, "yeni", f"İlk kez görüldü ({d.get('ip', '')})", now)
        elif not k.get("online"):
            event(con, mac, "geldi", f"Ağa bağlandı ({d.get('ip', '')})", now)
        elif k.get("last_ip") and d.get("ip") and k["last_ip"] != d["ip"]:
            event(con, mac, "ip", f"Adresi değişti: {k['last_ip']} → {d['ip']}", now)
        con.execute("UPDATE devices SET online=1, miss=0 WHERE mac=?", (mac,))
    for mac, k in known.items():
        if mac in found or not k.get("online"):
            continue
        if (k.get("miss") or 0) + 1 >= MISSES:
            event(con, mac, "gitti", "Ağdan ayrıldı", now)
            con.execute("UPDATE devices SET online=0, miss=0 WHERE mac=?", (mac,))
        else:
            con.execute("UPDATE devices SET miss=COALESCE(miss,0)+1 WHERE mac=?", (mac,))


def events(con, limit: int = 200) -> list[dict]:
    rows = con.execute("""SELECT e.ts, e.mac, e.kind, e.text, d.name, d.hostname, d.vendor FROM events e
                          LEFT JOIN devices d ON d.mac = e.mac ORDER BY e.ts DESC, e.id DESC LIMIT ?""", (limit,)).fetchall()
    return [{"ts": r[0], "mac": r[1], "kind": r[2], "text": r[3], "name": r[4] or r[5] or r[6] or r[1]} for r in rows]


# ---------------------------------------------------------------- ağdan uyandırma
def magic_packet(mac: str) -> bytes:
    raw = bytes.fromhex(re.sub(r"[^0-9A-Fa-f]", "", mac))
    if len(raw) != 6:
        raise ValueError("Geçersiz MAC adresi")
    return b"\xff" * 6 + raw * 16


def wake(mac: str, subnet: str, local_ip: str) -> None:
    packet = magic_packet(mac)
    targets = {"255.255.255.255", str(ipaddress.ip_network(subnet, strict=False).broadcast_address)}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind((local_ip, 0))  # doğru ağ kartından çıksın
        except OSError:
            pass
        for t in targets:
            for port in (7, 9):
                s.sendto(packet, (t, port))


# ---------------------------------------------------------------- yerel servisler
PORTS = {80: ("Web arayüzü", "http"), 443: ("Güvenli web arayüzü", "https"), 8080: ("Web arayüzü", "http"),
         8443: ("Güvenli web arayüzü", "https"), 8000: ("Web arayüzü", "http"), 8008: ("Medya cihazı", "http"),
         8081: ("Web arayüzü", "http"), 5000: ("Cihaz paneli", "http"), 631: ("Yazıcı", "http"),
         9100: ("Yazıcı kapısı", ""), 554: ("Kamera / yayın", ""), 22: ("Uzak komut (SSH)", "")}
_NOPROXY = urllib.request.ProxyHandler({})


def _open(ip: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _title(url: str) -> str:
    # Ev cihazlarının sertifikaları kendinden imzalıdır; yalnızca sayfa başlığı okunur, bilgi gönderilmez.
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    opener = urllib.request.build_opener(_NOPROXY, urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(url, timeout=2.5) as r:
            body = r.read(20000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — başlık yoksa bağlantı yine listelenir
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    return " ".join(html.unescape(m.group(1)).split())[:60] if m else ""


def services(devices: list[dict], subnet: str) -> list[dict]:
    """devices: [{ip, mac, name}] — yalnızca ev ağındaki adresler yoklanır."""
    net = ipaddress.ip_network(subnet, strict=False)

    def inside(ip: str) -> bool:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return a in net and a.is_private

    jobs = [(d, p) for d in devices if inside(d.get("ip", "")) for p in PORTS]
    with cf.ThreadPoolExecutor(max_workers=64) as ex:
        hits = [(d, p) for (d, p), ok in zip(jobs, ex.map(lambda j: _open(j[0]["ip"], j[1]), jobs)) if ok]

    def describe(hit):
        d, port = hit
        kind, scheme = PORTS[port]
        default = {"http": 80, "https": 443}.get(scheme)
        url = f"{scheme}://{d['ip']}" + ("" if port == default else f":{port}") if scheme else ""
        return {"ip": d["ip"], "mac": d["mac"], "name": d.get("name") or d["ip"], "port": port, "kind": kind,
                "url": url, "title": _title(url) if url else ""}

    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        out = list(ex.map(describe, hits))
    return sorted(out, key=lambda s: (tuple(int(x) for x in s["ip"].split(".")), s["port"]))


# ---------------------------------------------------------------- düzenli hız kaydı
def quick_measure(gateway: str) -> dict:
    """Kısa ölçüm: gecikme, kayıp, indirme, yükleme. Ölçülemeyen None kalır."""
    p = netutil.ping("1.1.1.1", 20)
    m = {"ping": p.get("avg"), "loss": p.get("loss") if p.get("received") else 100.0,
         "down": None, "up": None, "path": netutil.route_kind()}
    for key, worker, sec in (("down", speed._down, 7.0), ("up", speed._up, 6.0)):
        try:
            m[key] = speed._load(worker, sec, gateway)["mbps"]
        except Exception:  # noqa: BLE001
            pass
    return m


def log_add(con, m: dict, now: float | None = None) -> None:
    now = now or time.time()
    con.execute("INSERT INTO speed_log(ts, data) VALUES(?,?)", (now, json.dumps(m)))
    con.execute("DELETE FROM speed_log WHERE ts < ?", (now - KEEP,))


def log_rows(con, limit: int = 1000) -> list[dict]:
    rows = con.execute("SELECT ts, data FROM speed_log ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [{"ts": r[0], **json.loads(r[1])} for r in rows]


def summary(rows: list[dict], plan_down: float) -> dict:
    """Paket hızının %80'inin altı 'düşük' sayılır. Akşam: 19.00–23.59."""
    downs = [r["down"] for r in rows if r.get("down") is not None]
    eve = [r["down"] for r in rows if r.get("down") is not None and time.localtime(r["ts"]).tm_hour >= 19]
    med = lambda v: round(statistics.median(v), 1) if v else None  # noqa: E731
    low = sum(1 for d in downs if plan_down and d < plan_down * 0.8)
    return {"count": len(rows), "down": med(downs), "evening": med(eve), "min": round(min(downs), 1) if downs else None,
            "low": low, "measured": len(downs), "plan_down": plan_down or None,
            "outage": sum(1 for r in rows if r.get("down") is None)}


def _when(ts: float) -> str:
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def _tr(v) -> str:
    return "" if v is None else str(v).replace(".", ",")


def report_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(["Tarih", "İndirme (Mbps)", "Yükleme (Mbps)", "Ping (ms)", "Paket kaybı (%)", "Bağlantı"])
    for r in reversed(rows):
        w.writerow([_when(r["ts"]), _tr(r.get("down")), _tr(r.get("up")), _tr(r.get("ping")), _tr(r.get("loss")),
                    {"kablo": "Kablo", "wifi": "Wi-Fi"}.get(r.get("path"), "")])
    return "﻿" + out.getvalue()  # Excel Türkçe karakterleri doğru açsın


def report_html(rows: list[dict], plan_down: float, outages: list[dict]) -> str:
    s = summary(rows, plan_down)
    trs = "".join(
        f"<tr{' class=low' if plan_down and r.get('down') is not None and r['down'] < plan_down * 0.8 else ''}><td>{_when(r['ts'])}</td>"
        f"<td>{_tr(r.get('down')) or 'ölçülemedi'}</td><td>{_tr(r.get('up'))}</td><td>{_tr(r.get('ping'))}</td><td>{_tr(r.get('loss'))}</td>"
        f"<td>{'Kablo' if r.get('path') == 'kablo' else 'Wi-Fi' if r.get('path') == 'wifi' else ''}</td></tr>" for r in reversed(rows))
    outs = "".join(f"<tr><td>{_when(o['start'])}</td><td>{_when(o['end']) if o.get('end') else 'sürüyor'}</td>"
                   f"<td>{'İnternet hattı' if o['cause'] == 'hat' else 'Modem / Wi-Fi'}</td></tr>" for o in outages)
    wifi = any(r.get("path") != "kablo" for r in rows)
    return f"""<!doctype html><html lang="tr"><meta charset="utf-8"><title>İnternet Ölçüm Raporu</title>
<style>body{{font:14px/1.5 Segoe UI,Arial,sans-serif;max-width:820px;margin:32px auto;padding:0 16px;color:#111}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}td,th{{border:1px solid #ccc;padding:5px 8px;text-align:left}}
tr.low td{{background:#fde8e8}}@media print{{button{{display:none}}}}</style>
<h1>İnternet Ölçüm Raporu</h1>
<p>Dönem: {_when(rows[-1]['ts']) if rows else '—'} – {_when(rows[0]['ts']) if rows else '—'}<br>
Abonelik indirme hızı: {_tr(plan_down) + ' Mbps' if plan_down else 'girilmedi'}<br>
Ölçüm sayısı: {s['count']} · Ortanca indirme: {_tr(s['down']) or '—'} Mbps · Akşam (19–24) ortancası: {_tr(s['evening']) or '—'} Mbps ·
En düşük: {_tr(s['min']) or '—'} Mbps{f" · Paketin %80’inin altında: {s['low']} ölçüm" if plan_down else ''}</p>
<button onclick="print()">Yazdır / PDF olarak kaydet</button>
<table><tr><th>Tarih</th><th>İndirme (Mbps)</th><th>Yükleme (Mbps)</th><th>Ping (ms)</th><th>Kayıp (%)</th><th>Bağlantı</th></tr>{trs}</table>
{f'<h2>Kesintiler</h2><table><tr><th>Başlangıç</th><th>Bitiş</th><th>Yer</th></tr>{outs}</table>' if outs else ''}
<p><small>Ölçümler ev ağındaki bir bilgisayardan Cloudflare sunucularına yapılmıştır.
{'Wi-Fi üzerinden yapılan ölçümler hat hızından düşük çıkabilir; resmi başvuru için kabloyla ölçüm önerilir. ' if wifi else ''}Bu rapor resmi hız ölçümü yerine geçmez.</small></p></html>"""


def due(hours: list[int], last: float, now: float) -> bool:
    """Seçili saatlerden birindeysek ve bu saatte henüz ölçülmediyse True."""
    t = time.localtime(now)
    return t.tm_hour in hours and (not last or time.strftime("%Y%m%d%H", time.localtime(last)) != time.strftime("%Y%m%d%H", t))


# ---------------------------------------------------------------- dış bildirim
def send(cfg: dict, title: str, body: str) -> list[str]:
    """Telegram ve/veya webhook. Dönen liste hata metinleridir; adres ve belirteç hiç yazılmaz."""
    jobs = []
    if cfg.get("tg_token") and cfg.get("tg_chat"):
        jobs.append(("Telegram", f"https://api.telegram.org/bot{cfg['tg_token']}/sendMessage",
                     {"chat_id": cfg["tg_chat"], "text": f"{title}\n{body}"}))
    if cfg.get("webhook"):
        jobs.append(("Webhook", cfg["webhook"], {"title": title, "text": f"{title}: {body}", "content": f"{title}: {body}"}))
    errors = []
    for name, url, data in jobs:
        try:
            req = urllib.request.Request(url, data=json.dumps(data).encode(), headers={"Content-Type": "application/json", "User-Agent": "EvAgi"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None)
            errors.append(f"{name} gönderilemedi" + (f" ({code})" if code else ""))
    return errors
