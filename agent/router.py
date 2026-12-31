"""TP-Link EX20v modem erişimi (tplinkrouterc6u kütüphanesi ile).

EX serisi modemler genellikle `user` ya da `admin` kullanıcı adıyla ve yerel (local) parola ile giriş yapar.
Modem aynı anda tek yönetici oturumuna izin verdiği için her işlem: giriş → işlem → çıkış.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.request

import credentials
from yollar import DATA

try:
    from tplinkrouterc6u import (Connection, TPLinkEXClient, TPLinkEXClientGCM,
                                 TPLinkEXClientGCMOAEP, TplinkRouterProvider)
    import ex20v
    AVAILABLE = True
except Exception:  # kütüphane yoksa ajan yine çalışır, yalnızca modem kontrolü kapanır
    AVAILABLE = False

_lock = threading.Lock()
_cls_cache: dict[str, type] = {}

WIFI_MAP = {
    "host_2g": "HOST_2G", "host_5g": "HOST_5G",
    "guest_2g": "GUEST_2G", "guest_5g": "GUEST_5G",
}


class RouterError(Exception):
    pass


def _url(host: str) -> str:
    return host if host.startswith("http") else f"http://{host}"


# ---------------------------------------------------------------- klasik web girişli modem (EX20v): tek kapı
on_block = None  # server.py: "giriş durduruldu" bayrağını kalıcı yazar
_backoff = {"until": 0.0, "step": 30}
_own_stale = False  # kendi oturumumuz modemde açık kalmış olabilir
_cache: dict = {}
BLOCKED = ("Modem kayıtlı kullanıcı adı ya da parolayı kabul etmedi; modem kilitlenmesin diye otomatik giriş durduruldu. "
           "Bilgisayardaki programda Modem sekmesinden parolayı yeniden kaydedin.")


def _wait(msg: str) -> RouterError:
    _backoff["until"] = time.time() + _backoff["step"]
    _backoff["step"] = min(_backoff["step"] * 2, 600)
    return RouterError(msg)


def _web_login(host: str, cfg: dict, state: dict):
    """Güvenlik kurallarından geçirip tek giriş denemesi yapar. state: ex20v.probe sonucu."""
    global _own_stale
    background = cfg.get("background")
    if cfg.get("router_blocked"):
        raise RouterError(BLOCKED)
    if state["tries"] >= 5:
        raise RouterError(f"Modem girişi kilitli. {state['wait'] // 60 + 1} dakika bekleyin.")
    if state["tries"] >= 3:
        raise RouterError(f"Modemde {state['tries']} hatalı deneme birikmiş; kilitlenmesin diye denenmedi. "
                          "Tarayıcıda modem sayfasına bir kez doğru parolayla girin.")
    if background and state["logged"] and not _own_stale:
        raise RouterError("Modemde başka bir oturum açık.")
    if background and time.time() < _backoff["until"]:
        raise RouterError("Modem girişi kısa süre bekletiliyor.")
    client = ex20v.EX20vClient(host, cfg["router_password"], cfg.get("router_user") or "admin")
    try:
        client.authorize()
    except ex20v.Refused as e:
        if e.ret == 71233 or ex20v.probe(host)["tries"] > state["tries"]:
            if on_block and not cfg.get("trial"):
                on_block()
            other = "user" if cfg.get("router_user") == "admin" else "admin"
            raise RouterError(f"Modem bu kullanıcı adı ve parolayı kabul etmedi. Parolayı denetleyin ya da kullanıcı "
                              f"adını '{other}' yapın. (Modem kodu: {e.ret})") from None
        raise _wait(f"Modem girişi şu an kabul etmedi (kod: {e.ret}). Biraz sonra yeniden deneyin.") from None
    except ex20v.TokenMissing as e:
        _own_stale = True
        try:
            (DATA / "giris_izi.json").write_text(json.dumps(e.trace, indent=1), encoding="utf-8")
        except OSError:
            pass
        raise _wait("Modem girişi kabul etti ama oturum açılamadı. Biraz sonra yeniden deneyin.") from None
    except Exception as e:  # noqa: BLE001 — ayrıntıda şifreli parola olabilir, yalnız tür yazılır
        print("Modem girişi hatası:", type(e).__name__, flush=True)
        raise _wait("Modem yanıt vermedi. Biraz sonra yeniden deneyin.") from None
    _backoff.update(until=0.0, step=30)
    return client


def _logout(r) -> None:
    global _own_stale
    try:
        r.logout()
        _own_stale = False
    except Exception:  # noqa: BLE001
        _own_stale = True


def _candidates():
    return [TPLinkEXClient, TPLinkEXClientGCM, TPLinkEXClientGCMOAEP]


def _connect(cfg: dict):
    if not AVAILABLE:
        raise RouterError("tplinkrouterc6u kurulu değil (pip install -r agent/requirements.txt)")
    host, user, pw = _url(cfg.get("router_host") or "192.168.1.1"), cfg.get("router_user") or "user", cfg.get("router_password")
    if not pw:
        raise RouterError("Modem parolası ayarlanmamış")
    key = host
    state = ex20v.probe(host)
    if not state["reachable"]:
        raise RouterError("Modeme ulaşılamadı. Bilgisayarın modeme bağlı olduğunu ve adresi denetleyin.")
    if state["web"]:  # başka istemci denenmez: her deneme modemin hatalı giriş sayacını artırır
        return _web_login(host, cfg, state)
    if cfg.get("router_web"):
        raise RouterError("Modem yanıt vermedi. Biraz sonra yeniden deneyin.")
    errors = []
    order = ([_cls_cache[key]] if key in _cls_cache else []) + [c for c in _candidates() if c is not _cls_cache.get(key)]
    for cls in order:
        try:
            r = cls(host, pw, user, timeout=15)
            r.authorize()
            _cls_cache[key] = cls
            return r
        except Exception as e:  # noqa: BLE001
            errors.append(f"{cls.__name__}: {e}")
    try:  # son çare: kütüphanenin otomatik seçimi
        r = TplinkRouterProvider.get_client(host, pw, user, timeout=15)
        r.authorize()
        _cls_cache[key] = type(r)
        return r
    except Exception as e:  # noqa: BLE001
        errors.append(f"Provider: {e}")
    print("Modem girişi başarısız:", " | ".join(errors[-4:]), flush=True)  # ayrıntı yalnız günlükte
    raise RouterError("Modeme giriş yapılamadı. Modemin açık, adresin, kullanıcı adının ve parolanın doğru "
                      "olduğunu denetleyin.")


def _session(cfg: dict, fn):
    with _lock:
        r = _connect(cfg)
        try:
            return fn(r)
        finally:
            _logout(r)

def _conn_name(t) -> str:
    return getattr(t, "value", str(t)) if t is not None else "unknown"


def status(cfg: dict) -> dict:
    key = (cfg.get("router_host"), cfg.get("router_user"), cfg.get("router_password"), bool(cfg.get("router_blocked")))
    if _cache.get("key") == key and time.time() - _cache["at"] < 30:
        return _cache["value"]

    def fn(r):
        if hasattr(r, "read"):  # TR EX20v: kendi okuyucumuz
            return r.read()
        s = r.get_status()
        fw = None
        try:
            f = r.get_firmware()
            fw = {"model": getattr(f, "model", None), "hardware": getattr(f, "hardware_version", None),
                  "firmware": getattr(f, "firmware_version", None)}
        except Exception:  # noqa: BLE001
            pass
        devices = [{
            "mac": d.macaddr.replace("-", ":").lower(), "ip": d.ipaddr, "hostname": d.hostname or "",
            "type": _conn_name(d.type), "signal": d.signal, "active": d.active,
            "down_speed": d.down_speed, "up_speed": d.up_speed,
        } for d in (s.devices or [])]
        return {
            "client": type(r).__name__,
            "firmware": fw,
            "wan_ip": s.wan_ipv4_addr, "lan_ip": s.lan_ipv4_addr, "wan_uptime": s.wan_ipv4_uptime,
            "conn_type": s.conn_type, "cpu": s.cpu_usage, "mem": s.mem_usage,
            "clients_total": s.clients_total, "wifi_clients": s.wifi_clients_total,
            "wired_clients": s.wired_total, "guest_clients": s.guest_clients_total,
            "wifi": {"host_2g": s.wifi_2g_enable, "host_5g": s.wifi_5g_enable,
                     "guest_2g": s.guest_2g_enable, "guest_5g": s.guest_5g_enable},
            "devices": devices,
            "can_block": hasattr(r, "block_device"),
        }
    try:
        value = _session(cfg, fn)
    except RouterError:
        raise
    except Exception as e:  # noqa: BLE001
        print("Modem verisi okunamadı:", type(e).__name__, flush=True)
        raise RouterError("Modeme giriş yapıldı ama cihaz ve Wi-Fi bilgileri henüz okunamıyor.") from None
    _cache.update(key=key, at=time.time(), value=value)
    return value


def connect(cfg: dict) -> dict:
    """Parolayı kaydetmeden önceki deneme: giriş yeterlidir; okunabilen veriler sınama raporuna yazılır."""
    if not AVAILABLE:
        raise RouterError("Modem kütüphanesi kurulu değil")
    host = _url(cfg.get("router_host") or "192.168.1.1")
    state = ex20v.probe(host)
    if not state["web"]:
        info = status(cfg)
        return {"client": info["client"], "firmware": info["firmware"], "web": False, "readable": True}
    report = {"before": state}
    with _lock:
        r = _web_login(host, {**cfg, "trial": True, "router_blocked": False, "background": False}, state)
        try:
            report["objects"] = r.diagnose()
        finally:
            _logout(r)
    report["after"] = ex20v.probe(host)
    try:
        (DATA / "tani.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    _cache.clear()
    readable = any(o.get("count") and o.get("fields") for o in report["objects"])
    return {"client": type(r).__name__, "firmware": None, "web": True, "readable": readable}


def set_wifi(cfg: dict, band: str, enable: bool) -> None:
    if band not in WIFI_MAP:
        raise RouterError("Geçersiz bant")
    _cache.clear()
    _session(cfg, lambda r: r.switch_wifi(band, enable) if hasattr(r, "switch_wifi")
             else r.set_wifi(getattr(Connection, WIFI_MAP[band]), enable))


def reboot(cfg: dict) -> None:
    _cache.clear()
    _session(cfg, lambda r: r.restart() if hasattr(r, "restart") else r.reboot())


def block(cfg: dict, mac: str, name: str = "", unblock: bool = False) -> bool:
    """Modem destekliyorsa kara listeye ekler. Desteklemiyorsa False döner (arayüz menü yolunu gösterir)."""
    def fn(r):
        if unblock:
            if not hasattr(r, "unblock_device"):
                return False
            r.unblock_device(mac)
            return True
        if not hasattr(r, "block_device"):
            return False
        r.block_device(mac, name)
        return True
    return _session(cfg, fn)


# ---------------------------------------------------------------- marka algılama + varsayılan giriş
def detect_brand(host: str, timeout: float = 4.0) -> dict:
    """Modem giriş sayfasını (LAN'da, proxy'siz) çekip markayı tahmin eder."""
    url = _url(host)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    body, hdr = "", ""
    reachable = False
    for u in ([url] if url.startswith("https") else [url, url.replace("http://", "https://", 1)]):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "ex20v-agent"})
            # LAN modemine gidildiği için sistem/çevre proxy'si atlanır.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=ctx))
            with opener.open(req, timeout=timeout) as r:
                reachable = True
                hdr = " ".join(f"{k}:{v}" for k, v in r.headers.items())
                body = r.read(60000).decode("utf-8", "replace")
            break
        except Exception:  # noqa: BLE001
            continue
    return {"reachable": reachable, "brand": credentials.detect_brand(body, hdr)}
