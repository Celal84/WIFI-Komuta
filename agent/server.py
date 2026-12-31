"""EX20v Ağ Kontrol Merkezi — yerel Windows ajanı.

Çalıştırma:  python agent/server.py   (veya baslat.bat)
API + arayüz: http://<PC-IP>:8080
"""
from __future__ import annotations

import ipaddress
import json
import os
import platform
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai  # noqa: E402
import araclar  # noqa: E402
import credentials  # noqa: E402
import doktor
import kesif  # noqa: E402
import guncelle  # noqa: E402
import netsh_parser  # noqa: E402
import netutil  # noqa: E402
import remote  # noqa: E402
import router  # noqa: E402
import speed  # noqa: E402
import watch  # noqa: E402
import winutil  # noqa: E402
from yollar import DATA, FROZEN, ROOT  # noqa: E402

VERSION = "1.10.1"
APP_NAME = "EX20v Ağ Kontrol Merkezi"
HOME_TITLE = "Ev Ağım"  # telefonda Ana Ekran simgesinin adı (internet sürümü: "Ağ Kontrol")
DB_PATH = DATA / "ex20v.db"
CFG_PATH = DATA / "config.json"
PORT = int(os.environ.get("EX20V_PORT", "8080"))

# Yalnızca bu kaynaklar ajanın yanıtlarını okuyabilir (diğer sitelerin cihaz listesini çekmesini engeller).
ALLOWED_ORIGINS = {
    "https://celal84.github.io",
    f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}",
}
ALLOWED_ORIGINS |= {o.strip() for o in os.environ.get("EX20V_ORIGINS", "").split(",") if o.strip()}

# Sunulacak arayüz dosyaları (repo kökünün tamamı değil — config ve veritabanı dışarı açılmaz).
STATIC = {"": "index.html", "index.html": "index.html", "manifest.json": "manifest.json", "sw.js": "sw.js",
          "icons/icon-192.png": "icons/icon-192.png", "icons/icon-512.png": "icons/icon-512.png",
          "icons/apple-touch-icon.png": "icons/apple-touch-icon.png"}


# ---------------------------------------------------------------- yapılandırma
SECRET_FIELDS = ("router_password", "pair_secret", "tg_token", "webhook")  # diskte Windows hesabına bağlı şifreli durur

def load_cfg() -> dict:
    cfg = {}
    if CFG_PATH.exists():
        try:
            cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        except ValueError:
            cfg = {}
    changed = any(k in cfg for k in SECRET_FIELDS)  # 1.5.0 ve öncesinin düz metin kaydı: şifreleyerek yeniden yaz
    cfg.pop("_sealed_bad", None)
    for k, v in (cfg.pop("sealed", None) or {}).items():
        try:
            cfg[k] = ai.unseal(v)
        except (ai.AIError, ValueError):
            cfg.setdefault("_sealed_bad", {})[k] = v  # silinmez, dosyada kalır
            print(f"  Kayıtlı {k} okunamadı, yeniden girilmesi gerekir.", flush=True)
    if not cfg.get("agent_key"):
        cfg["agent_key"] = f"{secrets.randbelow(10**6):06d}"
        changed = True
    cfg.setdefault("router_host", "192.168.1.1")
    cfg.setdefault("router_user", "user")
    cfg.setdefault("subnet", "192.168.1.0/24")
    if changed:
        save_cfg(cfg)
    return cfg


def save_cfg(cfg: dict) -> None:
    CFG_PATH.parent.mkdir(exist_ok=True)
    out = {k: v for k, v in cfg.items() if k not in SECRET_FIELDS and k != "_sealed_bad"}
    out["sealed"] = {**cfg.get("_sealed_bad", {}), **{k: ai.seal(cfg[k]) for k in SECRET_FIELDS if cfg.get(k)}}
    CFG_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


CFG = load_cfg()


def _router_block() -> None:
    CFG["router_blocked"] = True
    save_cfg(CFG)


router.on_block = _router_block


# ---------------------------------------------------------------- veritabanı
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS devices(
            mac TEXT PRIMARY KEY, name TEXT DEFAULT '', category TEXT DEFAULT '', trusted INTEGER DEFAULT 0,
            hostname TEXT DEFAULT '', vendor TEXT DEFAULT '', last_ip TEXT DEFAULT '',
            first_seen REAL, last_seen REAL);
        CREATE TABLE IF NOT EXISTS measurements(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, data TEXT);
        CREATE TABLE IF NOT EXISTS speed_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, data TEXT);
        CREATE TABLE IF NOT EXISTS speed_done(action TEXT PRIMARY KEY, ts REAL);
        """)
        araclar.init(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(devices)")}
        for col, kind in (("info", "TEXT DEFAULT ''"), ("info_ts", "REAL DEFAULT 0")):
            if col not in cols:
                con.execute(f"ALTER TABLE devices ADD COLUMN {col} {kind}")


init_db()
WATCHER: watch.Watcher | None = None  # main() içinde kurulur
REMOTE: remote.Remote | None = None


# ---------------------------------------------------------------- uygulama
app = FastAPI(title=APP_NAME, version=VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.middleware("http")
async def cors(request: Request, call_next):
    origin = request.headers.get("origin")
    if not _is_remote(request) and not _host_ok(request.headers.get("host", "")):
        return JSONResponse(status_code=403, content={"detail": "Bu adresten erişime izin yok"})
    ok = origin in ALLOWED_ORIGINS or (origin and _same_host(origin, request))
    if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
        resp = Response(status_code=204 if ok else 403)
    elif origin and not ok and request.method not in ("GET", "HEAD"):
        # Başka sitelerden gelen "basit" POST isteklerini (CSRF) reddet
        resp = JSONResponse(status_code=403, content={"detail": "Bu kaynaktan erişime izin yok"})
    elif request.scope.get("wk_remote") and not request.scope.get("wk_auth"):
        resp = JSONResponse(status_code=401, content={"detail": "Eşleştirme geçersiz. Bilgisayardaki QR kodu yeniden okutun."})
    elif request.scope.get("wk_remote") and not request.url.path.startswith("/api/"):
        resp = JSONResponse(status_code=404, content={"detail": "Yok"})
    else:
        resp = await call_next(request)
    if ok:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Agent-Key, X-Pair-Token"
        resp.headers["Access-Control-Max-Age"] = "600"
        # Chrome "Private/Local Network Access" ön kontrolü (HTTPS sayfadan localhost'a istek)
        if request.headers.get("access-control-request-private-network"):
            resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


def _host_ok(host: str) -> bool:
    """DNS rebinding koruması: yalnızca IP, localhost ya da noktasız/.local bilgisayar adı. İnternet alan adları reddedilir."""
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    name = name.strip("[]").rstrip(".").lower()
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and ("." not in name or name.endswith((".local", ".localhost")))

def _same_host(origin: str, request: Request) -> bool:
    return origin.rstrip("/") == f"{request.url.scheme}://{request.headers.get('host', '')}"


def _is_remote(request: Request) -> bool:
    """Tünelden gelen istek. cloudflared bu bilgisayardan bağlandığı için adresine bakılmaz."""
    return bool(request.scope.get("wk_remote"))


def _is_loopback(request: Request) -> bool:
    if _is_remote(request):
        return False
    return (request.client.host if request.client else "") in ("127.0.0.1", "::1", "localhost")


KEY_TRIES, KEY_LOCK = 10, 300
_bad_keys: dict[str, list[float]] = {}

def require_key(request: Request) -> None:
    """Modemi değiştiren işlemler anahtar ister. Aynı PC'den (localhost) gelen isteklerde gerekmez."""
    if _is_loopback(request) or _is_remote(request):  # uzak istek zaten belirteçle doğrulandı
        return
    given, ip, now = request.headers.get("x-agent-key"), request.client.host if request.client else "", time.time()
    bad = [t for t in _bad_keys.get(ip, []) if now - t < KEY_LOCK]
    if len(bad) >= KEY_TRIES:
        raise HTTPException(429, "Çok fazla yanlış anahtar denendi. 5 dakika sonra yeniden deneyin.")
    if given != CFG["agent_key"]:
        if given:
            _bad_keys[ip] = [*bad, now]
        raise HTTPException(401, "Ajan anahtarı gerekli (bilgisayarda Özet → iPhone'da Kullan ekranında yazıyor)")


def router_call(fn, *a, **kw):
    try:
        return fn(CFG, *a, **kw)
    except router.RouterError as e:
        raise HTTPException(502, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        print("Modem hatası:", type(e).__name__, flush=True)
        raise HTTPException(502, "Modem işlemi tamamlanamadı.") from None


# ---------------------------------------------------------------- genel
@app.get("/api/health")
def health(request: Request):
    return {
        "ok": True, "app": APP_NAME, "version": VERSION, "platform": platform.system(),
        "hostname": socket.gethostname(), "pc_ip": netutil.local_ip(CFG["router_host"]), "port": PORT,
        "router_host": CFG["router_host"], "router_configured": bool(CFG.get("router_password")),
        "router_pw_default": bool(CFG.get("router_password")) and credentials.is_default(CFG.get("router_user", ""), CFG.get("router_password", "")),
        "router_lib": router.AVAILABLE, "wifi_supported": netutil.IS_WIN,
        "key_required": not _is_loopback(request), "desktop": FROZEN, "watch": True, "remote": _is_remote(request),
        "remote_enabled": bool(CFG.get("remote")),
    }


@app.get("/api/key")
def key(request: Request):
    """Anahtar yalnızca ajanın çalıştığı PC'ye verilir."""
    if not _is_loopback(request):
        raise HTTPException(403, "Yalnızca ajanın çalıştığı bilgisayardan alınabilir")
    return {"key": CFG["agent_key"]}


@app.get("/api/ping")
def api_ping(host: str | None = None, count: int = 10):
    host = host or CFG["router_host"]
    if not all(c.isalnum() or c in ".-:" for c in host):
        raise HTTPException(400, "Geçersiz adres")
    return {"host": host, **netutil.ping(host, count)}


@app.get("/api/dns")
def api_dns():
    return {"results": netutil.dns_benchmark()}


# ---------------------------------------------------------------- cihazlar
class DeviceMeta(BaseModel):
    name: str | None = None
    category: str | None = None
    trusted: bool | None = None


_scan_lock = threading.Lock()
_id_lock = threading.Lock()
IDENTIFY_EVERY = 6 * 3600


def _info(row) -> dict:
    try:
        return json.loads(row["info"] or "{}") if row else {}
    except (ValueError, KeyError, IndexError):
        return {}


def identify_devices(targets: dict[str, str]) -> None:
    """targets: mac -> ip. Cihazların duyurduğu ad/marka/model okunup kaydedilir."""
    if not targets or not _id_lock.acquire(blocking=False):
        return
    try:
        found = kesif.identify(list(targets.values()), netutil.local_ip(CFG["router_host"]))
        with db() as con:
            for mac, ip in targets.items():
                new = found.get(ip)
                if new is None:
                    continue
                old = _info(con.execute("SELECT info FROM devices WHERE mac=?", (mac,)).fetchone())
                # uyuyan cihaz bu turda susabilir: eski bilgi silinmez
                merged = {**old, **{k: v for k, v in new.items() if v}}
                if ip == CFG["router_host"]:  # modemin medya paylaşımı onu bilgisayar gibi göstermesin
                    name = new.get("name", "")
                    merged = {**new, "type": "Modem / Ağ", "os": "", "name": "" if name.startswith("MediaShare") else name,
                              "model": "" if "uShare" in new.get("model", "") else new.get("model", "")}
                con.execute("UPDATE devices SET info=?, info_ts=? WHERE mac=?",
                            (json.dumps(merged, ensure_ascii=False), time.time(), mac))
    finally:
        _id_lock.release()


@app.post("/api/devices/identify")
def api_identify(request: Request):
    require_key(request)
    with db() as con:
        targets = {r["mac"]: r["last_ip"] for r in con.execute("SELECT mac, last_ip FROM devices WHERE last_seen > ?", (time.time() - 900,))}
    identify_devices(targets)
    return {"ok": True}


@app.get("/api/devices")
def api_devices():
    with _scan_lock:  # nöbetçi ile arayüz aynı anda taramasın
        return scan_devices()


def scan_background() -> dict:
    with _scan_lock:
        return scan_devices(background=True)

def scan_devices(background: bool = False) -> dict:
    now = time.time()
    fresh = []
    found: dict[str, dict] = {}
    for d in netutil.scan(CFG["subnet"]):
        if d["mac"]:
            found[d["mac"]] = {**d, "source": "tarama"}

    router_info, router_err = None, None
    if CFG.get("router_password"):
        try:
            router_info = router.status({**CFG, "background": True} if background else CFG)
            for rd in router_info["devices"]:
                cur = found.get(rd["mac"], {"self": False})
                found[rd["mac"]] = {**cur, "ip": rd["ip"] or cur.get("ip", ""), "mac": rd["mac"],
                                    "hostname": rd["hostname"] or cur.get("hostname", ""),
                                    "type": rd["type"], "signal": rd["signal"], "source": "modem"}
        except Exception as e:  # noqa: BLE001
            router_err = str(e)

    out = []
    with db() as con:
        known = {r["mac"]: dict(r) for r in con.execute("SELECT * FROM devices")}
        for mac, d in found.items():
            k = known.get(mac)
            vend = netutil.vendor(mac)
            if k is None:
                con.execute("INSERT INTO devices(mac, hostname, vendor, last_ip, first_seen, last_seen) VALUES(?,?,?,?,?,?)",
                            (mac, d.get("hostname", ""), vend, d.get("ip", ""), now, now))
                k = {"name": "", "category": "", "trusted": 0, "first_seen": now, "info": "", "info_ts": 0}
                if not d.get("self") and d.get("ip") != CFG["router_host"]:
                    fresh.append({**d, "vendor": vend})
            else:
                con.execute("UPDATE devices SET hostname=COALESCE(NULLIF(?,''),hostname), vendor=?, last_ip=?, last_seen=? WHERE mac=?",
                            (d.get("hostname", ""), vend, d.get("ip", ""), now, mac))
            is_gw = d.get("ip") == CFG["router_host"]
            out.append({
                **d, "vendor": vend, "random_mac": netutil.is_random_mac(mac),
                "name": k["name"] or ("EX20v Modem" if is_gw else ""), "category": k["category"] or ("Modem" if is_gw else ""),
                "trusted": bool(k["trusted"]) or is_gw or d.get("self", False),
                "first_seen": k["first_seen"], "online": True, "info": _info(k),
            })
        seen = set(found)
        if found:  # boş tarama = bilgisayar ağda değil; herkes "ayrıldı" sayılmasın
            araclar.track(con, found, known, now)
        for mac, k in known.items():  # şu an çevrimdışı olan bilinen cihazlar
            if mac not in seen:
                out.append({"mac": mac, "ip": k["last_ip"], "hostname": k["hostname"], "vendor": k["vendor"],
                            "random_mac": netutil.is_random_mac(mac), "name": k["name"], "category": k["category"],
                            "trusted": bool(k["trusted"]), "first_seen": k["first_seen"], "last_seen": k["last_seen"],
                            "online": False, "self": False, "info": _info(k)})
    if fresh and WATCHER:
        threading.Thread(target=WATCHER.new_devices, args=(fresh,), daemon=True).start()
    stale = {d["mac"]: d["ip"] for d in out if d["online"] and d.get("ip")
             and now - ((known.get(d["mac"]) or {}).get("info_ts") or 0) > IDENTIFY_EVERY}
    if stale:
        threading.Thread(target=identify_devices, args=(stale,), daemon=True).start()
    out.sort(key=lambda d: (not d["online"], tuple(int(x) for x in (d.get("ip") or "999.0.0.0").split("."))))
    return {"devices": out, "router": bool(router_info), "router_error": router_err,
            "can_block": bool(router_info and router_info.get("can_block")), "scanned_at": now}


@app.put("/api/devices/{mac}")
def api_device_update(mac: str, meta: DeviceMeta, request: Request):
    require_key(request)
    mac = netutil.norm_mac(mac)
    with db() as con:
        if not con.execute("SELECT 1 FROM devices WHERE mac=?", (mac,)).fetchone():
            con.execute("INSERT INTO devices(mac, first_seen, last_seen) VALUES(?,?,?)", (mac, time.time(), time.time()))
        for field in ("name", "category"):
            v = getattr(meta, field)
            if v is not None:
                con.execute(f"UPDATE devices SET {field}=? WHERE mac=?", (v.strip()[:60], mac))
        if meta.trusted is not None:
            con.execute("UPDATE devices SET trusted=? WHERE mac=?", (int(meta.trusted), mac))
    return {"ok": True}


@app.delete("/api/devices/{mac}")
def api_device_delete(mac: str, request: Request):
    require_key(request)
    with db() as con:
        con.execute("DELETE FROM devices WHERE mac=?", (netutil.norm_mac(mac),))
    return {"ok": True}


# ---------------------------------------------------------------- Wi-Fi
@app.get("/api/wifi")
def api_wifi(refresh: bool = True):
    if not netutil.IS_WIN:
        raise HTTPException(501, "Wi-Fi kanal analizi yalnızca Windows'ta çalışır")
    if refresh:
        netutil.trigger_wlan_scan()
    itxt = netutil.run(["netsh", "wlan", "show", "interfaces"])
    ntxt = netutil.run(["netsh", "wlan", "show", "networks", "mode=bssid"])
    ifaces = netsh_parser.parse_interfaces(itxt)
    nets = netsh_parser.parse_networks(ntxt)
    if not nets and netsh_parser.needs_location_permission(ntxt + itxt):
        netutil.open_location_settings()
        return JSONResponse(status_code=409, content={
            "error": "location_permission",
            "detail": "Windows konum izni kapalı. Ayarlar > Gizlilik ve güvenlik > Konum: 'Konum hizmetleri' ve "
                      "'Masaüstü uygulamalarının konumunuza erişmesine izin ver' seçeneklerini açın."})
    if not ifaces:
        return JSONResponse(status_code=404, content={
            "error": "no_wifi", "detail": "Bu bilgisayarda Wi-Fi bağdaştırıcısı bulunamadı (kablolu bağlantıda kanal analizi yapılamaz)."})
    conn = next((i for i in ifaces if i.get("connected")), ifaces[0])
    own_bssids = {n["bssid"] for n in nets if conn.get("ssid") and n["ssid"] == conn["ssid"]}
    rec = netsh_parser.recommend(nets, conn.get("ssid"), own_bssids)
    same_ssid_5g = any(n["band"] == "5" for n in nets if n["bssid"] in own_bssids)
    return {"interface": conn, "networks": nets, "recommendation": rec,
            "smart_connect_warning": conn.get("band") == "2.4",
            "own_5g_visible": same_ssid_5g}


# ---------------------------------------------------------------- modem kontrolü
class RouterCfg(BaseModel):
    host: str = "192.168.1.1"
    username: str = "user"
    password: str


class WifiToggle(BaseModel):
    band: str
    enable: bool


class MacBody(BaseModel):
    mac: str
    name: str = ""


@app.get("/api/router/detect")
def api_router_detect(host: str | None = None):
    try:
        return router.detect_brand((host or CFG["router_host"]).strip())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Algılama hatası: {e}") from e


@app.post("/api/router/config")
def api_router_config(body: RouterCfg, request: Request):
    require_key(request)
    if not _is_loopback(request):
        raise HTTPException(403, "Modem parolası yalnızca bilgisayardaki programdan kaydedilir")
    test = {**CFG, "router_host": body.host.strip(), "router_user": body.username.strip() or "user",
            "router_password": body.password}
    try:
        info = router.connect(test)
    except router.RouterError as e:
        raise HTTPException(502, str(e)) from e
    except Exception as e:  # noqa: BLE001
        print("Modem bağlantısı hatası:", type(e).__name__, flush=True)
        raise HTTPException(502, "Modeme bağlanılamadı. Biraz sonra yeniden deneyin.") from None
    CFG.update({k: test[k] for k in ("router_host", "router_user", "router_password")})
    CFG.update(router_blocked=False, router_web=info["web"])
    CFG.get("_sealed_bad", {}).pop("router_password", None)
    save_cfg(CFG)
    return {"ok": True, "client": info["client"], "firmware": info["firmware"], "readable": info["readable"],
            "is_default": credentials.is_default(test["router_user"], test["router_password"])}


@app.delete("/api/router/config")
def api_router_forget(request: Request):
    require_key(request)
    for k in ("router_password", "router_blocked", "router_web"):
        CFG.pop(k, None)
    CFG.get("_sealed_bad", {}).pop("router_password", None)
    save_cfg(CFG)
    return {"ok": True}


@app.get("/api/router/status")
def api_router_status():
    if not CFG.get("router_password"):
        raise HTTPException(412, "Modem bağlantısı ayarlanmamış")
    return router_call(router.status)


@app.post("/api/router/wifi")
def api_router_wifi(body: WifiToggle, request: Request):
    require_key(request)
    if _is_remote(request) and not body.enable and body.band.startswith("host_"):
        raise HTTPException(409, "Uzaktan ana Wi-Fi kapatılamaz: evdeki bilgisayarın bağlantısı da kesilir ve geri açamazsınız.")
    router_call(router.set_wifi, body.band, body.enable)
    return {"ok": True}


@app.post("/api/router/reboot")
def api_router_reboot(request: Request):
    require_key(request)
    router_call(router.reboot)
    return {"ok": True}


@app.post("/api/router/block")
def api_router_block(body: MacBody, request: Request):
    require_key(request)
    done = router_call(router.block, netutil.norm_mac(body.mac), body.name)
    return {"ok": done, "fallback": not done}


@app.post("/api/router/unblock")
def api_router_unblock(body: MacBody, request: Request):
    require_key(request)
    done = router_call(router.block, netutil.norm_mac(body.mac), unblock=True)
    return {"ok": done, "fallback": not done}


# ---------------------------------------------------------------- geçmiş
@app.get("/api/history")
def api_history(limit: int = 200):
    with db() as con:
        rows = con.execute("SELECT id, ts, data FROM measurements ORDER BY ts DESC LIMIT ?", (min(limit, 2000),)).fetchall()
    return {"items": [{"id": r["id"], "ts": r["ts"], **json.loads(r["data"])} for r in rows]}


@app.post("/api/history")
async def api_history_add(request: Request):
    body = await request.json()
    items = body if isinstance(body, list) else [body]
    with db() as con:
        for it in items[:2000]:
            if not isinstance(it, dict):
                continue
            try:
                ts = float(it.pop("ts", 0)) or time.time() * 1000  # milisaniye
            except (TypeError, ValueError):
                ts = time.time() * 1000
            it.pop("id", None)
            con.execute("INSERT INTO measurements(ts, data) VALUES(?,?)", (ts, json.dumps(it, ensure_ascii=False)))
    return {"ok": True, "count": len(items)}


@app.delete("/api/history/{mid}")
def api_history_delete(mid: int, request: Request):
    require_key(request)
    with db() as con:
        con.execute("DELETE FROM measurements WHERE id=?", (mid,))
    return {"ok": True}


# ---------------------------------------------------------------- Ağ Nöbetçisi
def modem_up() -> bool:
    host = CFG["router_host"].split("//")[-1].split("/")[0].split(":")[0]
    return netutil.ping(host, 2)["received"] > 0 or watch._tcp((host, 80), 2)


@app.get("/api/watch")
def api_watch(hours: float = 24):
    if not WATCHER:
        raise HTTPException(503, "Nöbetçi çalışmıyor")
    return WATCHER.report(min(max(hours, 1), 24 * 90))


@app.get("/api/autostart")
def api_autostart():
    return {"supported": winutil.IS_WIN, "enabled": winutil.autostart()}


class Toggle(BaseModel):
    enable: bool


@app.post("/api/autostart")
def api_autostart_set(body: Toggle, request: Request):
    require_key(request)
    if not winutil.IS_WIN:
        raise HTTPException(400, "Yalnızca Windows'ta desteklenir")
    winutil.set_autostart(body.enable)
    return {"supported": True, "enabled": winutil.autostart()}


@app.get("/api/update")
def api_update():
    if not FROZEN:
        return {"supported": False}
    try:
        return {"supported": True, **guncelle.check(VERSION)}
    except (OSError, ValueError):
        raise HTTPException(502, "Sürüm bilgisi alınamadı. İnternet bağlantınızı denetleyin.") from None


@app.post("/api/update")
def api_update_install(request: Request):
    """Yalnızca bu bilgisayardaki pencereden; adres istekten değil GitHub yanıtından alınır."""
    if not _is_loopback(request):
        raise HTTPException(403, "Güncelleme yalnızca bilgisayardaki programdan yapılabilir")
    if not FROZEN:
        raise HTTPException(400, "Yalnızca kurulu Windows programında desteklenir")
    try:
        info = guncelle.check(VERSION)
        if not info["newer"]:
            raise HTTPException(409, "Program zaten güncel")
        guncelle.install(info["url"], DATA)
    except (OSError, ValueError):
        raise HTTPException(502, "Güncelleme indirilemedi. Biraz sonra yeniden deneyin.") from None
    return {"ok": True}


@app.post("/api/shutdown")
def api_shutdown(request: Request):
    """Yalnızca aynı bilgisayardan (durdur.bat ve sürüm güncellemesi kullanır)."""
    if not _is_loopback(request):
        raise HTTPException(403, "Yalnızca ajanın çalıştığı bilgisayardan kapatılabilir")
    if WATCHER:
        WATCHER.stop()
    if REMOTE:
        REMOTE.stop()
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return {"ok": True}


# ---------------------------------------------------------------- her yerden erişim
def pair_secret() -> str:
    if not CFG.get("pair_secret"):
        CFG["pair_secret"] = remote.new_secret()
        save_cfg(CFG)
    return CFG["pair_secret"]


def remote_info(request: Request) -> dict:
    if not REMOTE:
        raise HTTPException(503, "Her yerden erişim yalnızca Windows'ta çalışır")
    out = REMOTE.info()
    if _is_loopback(request) and out["enabled"]:  # eşleştirme sırrı yalnızca bu bilgisayarın ekranında görünür
        out["pair_url"] = f"{remote.SITE}#p={pair_secret()}"
    return out


class RemoteSet(BaseModel):
    enable: bool | None = None
    keep_awake: bool | None = None
    reset: bool = False


@app.get("/api/remote")
def api_remote(request: Request):
    return remote_info(request)


@app.post("/api/remote")
def api_remote_set(body: RemoteSet, request: Request):
    remote_info(request)
    if (body.enable is not None or body.reset) and not _is_loopback(request):
        raise HTTPException(403, "Bu ayar yalnızca evdeki bilgisayardan değiştirilebilir")
    require_key(request)
    if body.keep_awake is not None:
        CFG["keep_awake"] = REMOTE.keep_awake = body.keep_awake
    if body.enable is not None:
        CFG["remote"] = body.enable
    if body.reset:  # eski QR ile eşleşmiş bütün telefonların erişimi biter
        CFG["pair_secret"] = remote.new_secret()
    save_cfg(CFG)
    if body.reset:
        REMOTE.stop()
    if CFG.get("remote"):
        REMOTE.start()
    else:
        REMOTE.stop()
    return remote_info(request)


# ---------------------------------------------------------------- ağ denemeleri ve hızlandırma planı
SPEED = {"running": False, "step": "", "error": None}
_speed_lock = threading.Lock()


class SpeedStart(BaseModel):
    plan_down: float = 0


def _speed_job(plan_down: float) -> None:
    try:
        path = netutil.route_kind()
        w = api_wifi() if netutil.IS_WIN and path != "kablo" else None  # trafik kablodansa Wi-Fi bilgisi yanıltır
        outs = WATCHER.report(168)["outages"] if WATCHER else []
        m = speed.measure(CFG["router_host"], w if isinstance(w, dict) and w["interface"].get("connected") else None, outs,
                          lambda t: SPEED.update(step=t))
        m["path"] = path or ("wifi" if m["wifi"] else None)
        if m["down"] is None and m["ping"] is None:
            raise RuntimeError("İnternete ulaşılamadı")
        data = {"m": m, "plan_down": plan_down, "plan": speed.build_plan(m, plan_down)}
        with db() as con:
            con.execute("INSERT INTO speed_runs(ts, data) VALUES(?,?)", (time.time(), json.dumps(data, ensure_ascii=False)))
            con.execute("DELETE FROM speed_runs WHERE id NOT IN (SELECT id FROM speed_runs ORDER BY ts DESC LIMIT 60)")
    except Exception as e:  # noqa: BLE001
        SPEED["error"] = f"Ölçüm tamamlanamadı: {e}"
    finally:
        SPEED.update(running=False, step="")


def speed_runs(limit: int) -> list[dict]:
    with db() as con:
        rows = con.execute("SELECT id, ts, data FROM speed_runs ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [{"id": r["id"], "ts": r["ts"], **json.loads(r["data"])} for r in rows]


@app.get("/api/speed")
def api_speed():
    with db() as con:
        done = {r["action"]: r["ts"] for r in con.execute("SELECT * FROM speed_done")}
    return {**SPEED, "runs": speed_runs(10), "done": done}


@app.post("/api/speed")
def api_speed_start(body: SpeedStart, request: Request):
    require_key(request)
    with _speed_lock:
        if SPEED["running"]:
            return {"ok": True}
        SPEED.update(running=True, step="Kablosuz ağ inceleniyor", error=None)
    threading.Thread(target=_speed_job, args=(min(max(body.plan_down, 0), 10000),), daemon=True).start()
    return {"ok": True}


class Done(BaseModel):
    action: str
    done: bool


@app.post("/api/speed/done")
def api_speed_done(body: Done, request: Request):
    require_key(request)
    with db() as con:
        con.execute("DELETE FROM speed_done WHERE action=?", (body.action[:40],))
        if body.done:
            con.execute("INSERT INTO speed_done VALUES(?,?)", (body.action[:40], time.time()))
    return {"ok": True}


# ---------------------------------------------------------------- yapay zekâ (kullanıcının kendi API anahtarı)
class AiKey(BaseModel):
    key: str


def ai_info() -> dict:
    return {"configured": bool(CFG.get("ai_key")), "provider": CFG.get("ai_provider")}


@app.get("/api/ai")
def api_ai():
    return ai_info()


@app.post("/api/ai")
def api_ai_set(body: AiKey, request: Request):
    require_key(request)
    k = body.key.strip()
    if not 20 <= len(k) <= 300 or not k.isascii() or any(c.isspace() for c in k):
        raise HTTPException(400, "Bu bir API anahtarına benzemiyor")
    try:
        CFG["ai_provider"] = ai.check(k)
        CFG["ai_key"] = ai.seal(k)
    except ai.AIError as e:
        raise HTTPException(400, str(e)) from e
    save_cfg(CFG)
    return ai_info()


@app.delete("/api/ai")
def api_ai_del(request: Request):
    require_key(request)
    CFG.pop("ai_key", None)
    CFG.pop("ai_provider", None)
    save_cfg(CFG)
    return ai_info()


@app.post("/api/speed/ai")
def api_speed_ai(request: Request):
    require_key(request)
    if not CFG.get("ai_key"):
        raise HTTPException(400, "Önce API anahtarı girin")
    runs = speed_runs(1)
    if not runs:
        raise HTTPException(400, "Önce ağı ölçün")
    try:
        text = ai.comment(ai.unseal(CFG["ai_key"]), runs[0])
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from e
    data = {k: v for k, v in runs[0].items() if k not in ("id", "ts")} | {"ai": text}
    with db() as con:
        con.execute("UPDATE speed_runs SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), runs[0]["id"]))
    return {"text": text}


# ---------------------------------------------------------------- teşhis ve onarım
HEAL = {"running": False, "step": "", "result": None, "error": None}
_heal_lock = threading.Lock()


def _modem_ready() -> bool:
    return bool(CFG.get("router_password")) and not CFG.get("router_blocked")


def _heal_start(job) -> bool:
    with _heal_lock:
        if HEAL["running"]:
            return False
        HEAL.update(running=True, step="Başlıyor", result=None, error=None)

    def run():
        try:
            HEAL["result"] = job(lambda t: HEAL.update(step=t))
        except Exception as e:  # noqa: BLE001
            HEAL["error"] = f"Tamamlanamadı: {e}"
        finally:
            HEAL.update(running=False, step="")
    threading.Thread(target=run, daemon=True).start()
    return True


def _apply(action: str) -> str:
    """Modem dahil her onarım işlemi için tek uygulayıcı."""
    if action != "modem_reboot":
        return doktor.apply(action)
    router.reboot(CFG)
    CFG["last_auto_reboot"] = time.time()
    save_cfg(CFG)
    time.sleep(60)
    for _ in range(24):
        if watch.internet_up():
            break
        time.sleep(5)
    return "Modem yeniden başlatıldı"


def _reboot_allowed() -> bool:
    return bool(CFG.get("autoreboot")) and _modem_ready() and time.time() - CFG.get("last_auto_reboot", 0) > 6 * 3600


def _ask_ai(facts: dict, complaint: str) -> dict:
    return doktor.parse_ai(ai.ask(ai.unseal(CFG["ai_key"]), doktor.AI_SYSTEM, doktor.ai_payload(facts, complaint)))


def _heal_job(step, local: bool = False) -> dict:
    allowed = set(doktor.AUTO)
    if local:  # Windows izin penceresi ekranda onay ister
        allowed |= {"dns_fast", "adapter_restart"}
    if _reboot_allowed():
        allowed.add("modem_reboot")
    ask = (lambda f: _ask_ai(f, "Güvenli adımlardan sonra sorun sürüyor.")) if CFG.get("ai_key") else None
    out = doktor.heal(CFG["router_host"], _modem_ready(), step, run=_apply, allowed=allowed, ask=ask)
    if out["applied"]:
        with db() as con:
            araclar.event(con, "", "onarim", f"{out['before']['title']} → {', '.join(a['text'] for a in out['applied'])} → {out['after']['title']}")
    return {"kind": "heal", **out}


@app.get("/api/doctor")
def api_doctor():
    return {**HEAL, "actions": doktor.ACTIONS, "autoheal": bool(CFG.get("autoheal", True)), "autoreboot": bool(CFG.get("autoreboot")),
            "ai": bool(CFG.get("ai_key")), "modem_ready": _modem_ready()}


class DoctorRun(BaseModel):
    heal: bool = False


@app.post("/api/doctor")
def api_doctor_run(body: DoctorRun, request: Request):
    require_key(request)
    local = _is_loopback(request)
    _heal_start((lambda step: _heal_job(step, local)) if body.heal else
                lambda step: {"kind": "diagnose", "after": doktor.diagnose(CFG["router_host"], _modem_ready(), step)})
    return {"ok": True}


class Action(BaseModel):
    action: str


@app.post("/api/doctor/fix")
def api_doctor_fix(body: Action, request: Request):
    require_key(request)
    a = doktor.ACTIONS.get(body.action)
    if not a:
        raise HTTPException(400, "Bilinmeyen işlem")
    if a["admin"] and not _is_loopback(request):
        raise HTTPException(403, "Bu işlem Windows izni ister; yalnızca bilgisayarın başındayken yapılabilir")
    if body.action == "modem_reboot":
        if not _modem_ready():
            raise HTTPException(400, "Önce Modem ekranında modem parolasını kaydedin")
        router_call(router.reboot)
        return {"ok": True, "text": "Modem yeniden başlatılıyor"}
    try:
        text = doktor.apply(body.action)
    except (RuntimeError, OSError) as e:
        raise HTTPException(502, str(e)) from e
    with db() as con:
        araclar.event(con, "", "onarim", text)
    return {"ok": True, "text": text}


@app.post("/api/doctor/auto")
def api_doctor_auto(body: Toggle, request: Request):
    require_key(request)
    CFG["autoheal"] = body.enable
    save_cfg(CFG)
    return {"autoheal": body.enable}


@app.post("/api/doctor/autoreboot")
def api_doctor_autoreboot(body: Toggle, request: Request):
    require_key(request)
    CFG["autoreboot"] = body.enable
    save_cfg(CFG)
    return {"autoreboot": body.enable}


class Complaint(BaseModel):
    text: str = ""


@app.post("/api/doctor/ai")
def api_doctor_ai(body: Complaint, request: Request):
    require_key(request)
    if not CFG.get("ai_key"):
        raise HTTPException(400, "Önce Ayarlar'dan API anahtarı girin")
    d = doktor.diagnose(CFG["router_host"], _modem_ready())
    try:
        out = doktor.parse_ai(ai.ask(ai.unseal(CFG["ai_key"]), doktor.AI_SYSTEM, doktor.ai_payload(d["facts"], body.text)))
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from e
    return {**out, "diagnosis": d}


def on_outage(cause: str) -> None:
    """Nöbetçi kesinti görünce: ayar açıksa güvenli onarımı bir kez dener."""
    if not CFG.get("autoheal", True):
        return
    wanted = ("wifi_reconnect", "ip_renew") if cause == "modem" else ("dns_flush",)

    def job(step):
        done = []
        for a in wanted:
            if watch.internet_up():
                break
            step(doktor.ACTIONS[a]["title"])
            try:
                done.append(doktor.apply(a))
            except (RuntimeError, OSError) as e:
                done.append(f"{doktor.ACTIONS[a]['title']}: {e}")
        if cause != "modem" and _reboot_allowed() and not watch.internet_up():
            step(doktor.ACTIONS["modem_reboot"]["title"])
            try:
                done.append(_apply("modem_reboot"))
            except Exception as e:  # noqa: BLE001
                done.append(f"Modem yeniden başlatılamadı: {e}")
        with db() as con:
            where = "modem/Wi-Fi" if cause == "modem" else "internet hattı"
            araclar.event(con, "", "onarim", f"Kesinti ({where}): otomatik denendi: {', '.join(done) or 'gerek kalmadı'}")
        return None
    _heal_start(job)


# ---------------------------------------------------------------- araçlar
@app.get("/api/events")
def api_events(limit: int = 200):
    with db() as con:
        return {"items": araclar.events(con, min(max(limit, 1), 1000))}


@app.post("/api/wake/{mac}")
def api_wake(mac: str, request: Request):
    require_key(request)
    try:
        araclar.wake(netutil.norm_mac(mac), CFG["subnet"], netutil.local_ip(CFG["router_host"]))
    except (ValueError, OSError):
        raise HTTPException(400, "Uyandırma paketi gönderilemedi") from None
    return {"ok": True}


@app.get("/api/services")
def api_services(request: Request):
    require_key(request)

    def recent():
        with db() as con:
            return con.execute("SELECT mac, last_ip, name, hostname, vendor FROM devices WHERE last_seen > ?", (time.time() - 3600,)).fetchall()
    rows = recent()
    if not rows:
        api_devices()
        rows = recent()
    host = CFG["router_host"]
    devs = [{"mac": r["mac"], "ip": r["last_ip"], "name": r["name"] or ("Modem" if r["last_ip"] == host else r["hostname"] or r["vendor"])} for r in rows]
    if not any(d["ip"] == host for d in devs):
        devs.append({"mac": "", "ip": host, "name": "Modem"})
    return {"items": araclar.services(devs, CFG["subnet"]), "scanned": len(devs)}


MEASURE = {"running": False, "last": 0.0}
_measure_lock = threading.Lock()


def _measure_job() -> None:
    try:
        m = araclar.quick_measure(CFG["router_host"])
        with db() as con:
            araclar.log_add(con, m)
        if (m["loss"] or 0) > 5:
            alert("Paket kaybı yüksek", f"İnternette %{m['loss']:.0f} paket kaybı ölçüldü.")
    except Exception as e:  # noqa: BLE001
        print("Hız kaydı alınamadı:", type(e).__name__, flush=True)
    finally:
        MEASURE["running"] = False


def measure_start() -> bool:
    with _measure_lock:
        if MEASURE["running"] or SPEED["running"]:
            return False
        MEASURE.update(running=True, last=time.time())
    threading.Thread(target=_measure_job, daemon=True).start()
    return True


def schedule_loop() -> None:
    with db() as con:
        rows = araclar.log_rows(con, 1)
    MEASURE["last"] = rows[0]["ts"] if rows else 0.0
    loss_alert = 0.0
    while True:
        time.sleep(60)
        try:
            if CFG.get("schedule_hours") and araclar.due(CFG["schedule_hours"], MEASURE["last"], time.time()):
                measure_start()
            # Dış bildirim açıksa 5 dakikada bir kayıp denetimi (saatte en çok bir uyarı)
            if (CFG.get("tg_token") or CFG.get("webhook")) and int(time.time() // 60) % 5 == 0 and time.time() - loss_alert > 3600:
                p = netutil.ping("1.1.1.1", 20)
                if p["received"] and p["loss"] > 5 and not MEASURE["running"]:
                    loss_alert = time.time()
                    alert("Paket kaybı yüksek", f"İnternette %{p['loss']:.0f} paket kaybı ölçüldü.")
        except Exception as e:  # noqa: BLE001
            print("Zamanlayıcı hatası:", type(e).__name__, flush=True)


def _rows_and_outages() -> tuple[list[dict], list[dict]]:
    with db() as con:
        rows = araclar.log_rows(con)
    return rows, (WATCHER.report(24 * 30)["outages"] if WATCHER else [])


@app.get("/api/speedlog")
def api_speedlog():
    with db() as con:
        rows = araclar.log_rows(con)
    plan = float(CFG.get("plan_down") or 0)
    return {"running": MEASURE["running"], "hours": CFG.get("schedule_hours") or [], "plan_down": plan,
            "summary": araclar.summary(rows, plan), "items": rows[:60]}


class Schedule(BaseModel):
    hours: list[int] | None = None
    plan_down: float | None = None


@app.post("/api/speedlog/settings")
def api_speedlog_settings(body: Schedule, request: Request):
    require_key(request)
    if body.hours is not None:
        CFG["schedule_hours"] = sorted({h for h in body.hours if 0 <= h <= 23})[:6]
    if body.plan_down is not None:
        CFG["plan_down"] = min(max(body.plan_down, 0), 10000)
    save_cfg(CFG)
    return api_speedlog()


@app.post("/api/speedlog/run")
def api_speedlog_run(request: Request):
    require_key(request)
    if not measure_start() and not MEASURE["running"]:
        raise HTTPException(409, "Başka bir ölçüm sürüyor")
    return {"ok": True}


@app.get("/api/speedlog/csv")
def api_speedlog_csv():
    rows, _ = _rows_and_outages()
    return Response(araclar.report_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=internet-olcumleri.csv"})


@app.post("/api/speedlog/report")
def api_speedlog_report(request: Request):
    """Raporu bu bilgisayarın İndirilenler klasörüne yazar ve tarayıcıda açar."""
    if not _is_loopback(request):
        raise HTTPException(403, "Rapor dosyası yalnızca bilgisayardaki programdan oluşturulur")
    rows, outs = _rows_and_outages()
    if not rows:
        raise HTTPException(400, "Henüz ölçüm yok. Önce 'Şimdi Ölç' deyin.")
    folder = Path.home() / "Downloads"
    folder.mkdir(exist_ok=True)
    name = f"Internet_Raporu_{time.strftime('%Y-%m-%d_%H%M')}"
    page = folder / f"{name}.html"
    page.write_text(araclar.report_html(rows, float(CFG.get("plan_down") or 0), outs), encoding="utf-8")
    (folder / f"{name}.csv").write_text(araclar.report_csv(rows), encoding="utf-8", newline="")
    if winutil.IS_WIN:
        os.startfile(page)  # noqa: S606
    return {"file": str(page)}


# ---------------------------------------------------------------- dış bildirim
def alert(title: str, body: str) -> None:
    for e in araclar.send(CFG, title, body):
        print(" ", e, flush=True)


def notify_all(title: str, body: str) -> None:
    winutil.notify(title, body, f"http://localhost:{PORT}/")
    alert(title, body)


class Alerts(BaseModel):
    tg_token: str | None = None
    tg_chat: str | None = None
    webhook: str | None = None


def alerts_info() -> dict:  # kayıtlı gizli değerler geri verilmez
    return {"telegram": bool(CFG.get("tg_token") and CFG.get("tg_chat")), "webhook": bool(CFG.get("webhook"))}


@app.get("/api/alerts")
def api_alerts():
    return alerts_info()


@app.post("/api/alerts")
def api_alerts_set(body: Alerts, request: Request):
    if not _is_loopback(request):
        raise HTTPException(403, "Bildirim ayarı yalnızca bilgisayardaki programdan değiştirilebilir")
    if body.webhook and not body.webhook.strip().startswith(("https://", "http://")):
        raise HTTPException(400, "Webhook adresi http ile başlamalı")
    token = (body.tg_token or "").strip()
    if token and not re.fullmatch(r"\d{5,}:[\w-]{20,}", token):
        raise HTTPException(400, "Bu bir Telegram bot belirtecine benzemiyor")
    for k in ("tg_token", "tg_chat", "webhook"):
        v = getattr(body, k)
        if v is not None:  # boş metin ayarı siler
            CFG[k] = v.strip()[:500]
    save_cfg(CFG)
    return alerts_info()


@app.post("/api/alerts/test")
def api_alerts_test(request: Request):
    require_key(request)
    if not any(alerts_info().values()):
        raise HTTPException(400, "Önce Telegram ya da webhook kaydedin")
    errors = araclar.send(CFG, "Ev Ağım deneme bildirimi", "Bildirimler çalışıyor.")
    if errors:
        raise HTTPException(502, " · ".join(errors))
    return {"ok": True}


# ---------------------------------------------------------------- arayüz dosyaları
@app.get("/{path:path}")
def static(path: str):
    rel = STATIC.get(path)
    if rel is None:
        raise HTTPException(404)
    f = ROOT / rel
    if not f.exists():
        raise HTTPException(404)
    headers = {"Cache-Control": "no-cache"}
    if rel == "index.html":
        # Ana Ekrana eklenen simge, internet sürümünden ayırt edilsin diye farklı adlandırılır.
        html = f.read_text(encoding="utf-8").replace(
            'name="apple-mobile-web-app-title" content="Ağ Kontrol"',
            f'name="apple-mobile-web-app-title" content="{HOME_TITLE}"')
        return Response(html, media_type="text/html; charset=utf-8", headers=headers)
    if rel == "manifest.json":
        # start_url/scope verilmez: Ana Ekrana eklenen simge, QR ile gelinen adresi
        # (eşleştirme anahtarıyla birlikte) açar.
        man = json.loads(f.read_text(encoding="utf-8"))
        man.pop("start_url", None)
        man.pop("scope", None)
        man.update({"name": f"{HOME_TITLE} — {APP_NAME}", "short_name": HOME_TITLE})
        return Response(json.dumps(man, ensure_ascii=False), media_type="application/manifest+json", headers=headers)
    return FileResponse(f, headers=headers)


def _local(path: str, post: bool = False) -> dict | None:
    """Bu bilgisayarda zaten çalışan ajana istek atar; yoksa None."""
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method="POST" if post else "GET")
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def stop_running() -> bool:
    """Çalışan ajanı kapatır. Kapandıysa ya da zaten çalışmıyorsa True."""
    if not _local("/api/health"):
        return True
    _local("/api/shutdown", post=True)
    for _ in range(20):
        time.sleep(0.3)
        if not _local("/api/health"):
            return True
    return False


def _log_to_file() -> None:
    log = DATA / "ajan.log"
    if log.exists() and log.stat().st_size > 1_000_000:
        log.unlink()
    sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115


def main() -> None:
    global WATCHER, REMOTE
    background = "--arka-plan" in sys.argv
    if background:
        _log_to_file()  # pythonw'da konsol yoktur
    if "--durdur" in sys.argv:
        print("  Yardımcı program durduruldu." if stop_running() else "  Durdurulamadı.")
        return
    if "--bekle" in sys.argv:  # baslat.bat: arka plandaki program hazır olana kadar bekle
        for _ in range(60):
            if (_local("/api/health") or {}).get("version") == VERSION:
                return
            time.sleep(1)
        sys.exit(1)
    running = _local("/api/health")
    if running and running.get("version") == VERSION:
        print("  Yardımcı program zaten çalışıyor.")
        return
    if not stop_running():
        print("  Eski sürüm hâlâ açık. Eski baslat.bat penceresini kapatıp yeniden deneyin.")
        sys.exit(1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:  # nöbet başlamadan önce kapıyı al: aynı anda iki kopya kayıt yazmasın
        if winutil.IS_WIN:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", PORT))
    except OSError:
        print(f"  {PORT} numaralı bağlantı noktasını başka bir program kullanıyor.")
        sys.exit(1)
    if winutil.IS_WIN and background and "autostart" not in CFG:
        # İlk kurulumda açık gelir; Ayarlar'dan kapatılırsa bir daha kendiliğinden açılmaz.
        CFG["autostart"] = True
        save_cfg(CFG)
        winutil.set_autostart(True)
    elif FROZEN and winutil.run_value() and not winutil.autostart():
        winutil.set_autostart(True)  # eski baslat.bat kaydını bu programa çevir
    threading.Thread(target=netutil.ensure_oui, daemon=True).start()
    WATCHER = watch.Watcher(db, modem_up, scan_background, notify=notify_all, on_outage=on_outage)
    WATCHER.start()
    threading.Thread(target=schedule_loop, daemon=True).start()
    if winutil.IS_WIN:
        REMOTE = remote.Remote(app, DATA, VERSION, pair_secret)
        REMOTE.keep_awake = CFG.get("keep_awake", True)
        if CFG.get("remote"):
            REMOTE.start()
    ip = netutil.local_ip(CFG["router_host"])
    print(f"\n  {APP_NAME} ajanı v{VERSION}  ·  {time.strftime('%d.%m.%Y %H:%M')}")
    print(f"  Bu bilgisayar : http://localhost:{PORT}")
    print(f"  Telefon       : açılan sayfadaki QR kodu okutun  (veya http://{ip}:{PORT})")
    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


if __name__ == "__main__":
    main()
