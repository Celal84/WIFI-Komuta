"""Cihaz tanıma: ev ağındaki cihazların kendi duyurduğu ad, marka, model ve türü toplar.

Kaynaklar: mDNS (Bonjour), SSDP/UPnP, NetBIOS, web sayfası başlığı ve açık kapılar.
Ağdan gelen her metin güvenilmezdir: kısaltılır, denetim karakterleri atılır, yalnızca cihazın kendi adresine bağlanılır.
"""
from __future__ import annotations

import concurrent.futures as cf
import html
import ipaddress
import re
import socket
import struct
import time
import urllib.parse
import urllib.request

SERVICES = ("_services._dns-sd._udp", "_device-info._tcp", "_googlecast._tcp", "_airplay._tcp", "_raop._tcp",
            "_companion-link._tcp", "_ipp._tcp", "_printer._tcp", "_pdl-datastream._tcp", "_hap._tcp", "_smb._tcp",
            "_workstation._tcp", "_spotify-connect._tcp", "_androidtvremote2._tcp", "_amzn-wplay._tcp", "_miio._udp")
PORTS = {22: "SSH", 80: "Web", 443: "Güvenli web", 445: "Dosya paylaşımı", 554: "Kamera yayını", 631: "Yazdırma",
         3389: "Uzak masaüstü", 5000: "Medya/NAS", 8009: "Chromecast", 8080: "Web", 9100: "Yazıcı", 62078: "iPhone/iPad eşitleme"}
APPLE = {"iPhone": "Telefon", "iPad": "Tablet", "Mac": "Bilgisayar", "AppleTV": "TV / Medya", "AudioAccessory": "Akıllı Ev",
         "Watch": "Diğer"}


def clean(v, limit: int = 60) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(v or "")).strip()[:limit]


# ---------------------------------------------------------------- mDNS
def _qname(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p for p in (x.encode() for x in name.split(".")) if p) + b"\x00"


def dns_query(name: str, qtype: int = 12) -> bytes:
    return struct.pack(">6H", 0, 0, 1, 0, 0, 0) + _qname(name) + struct.pack(">2H", qtype, 0x8001)


def _name(data: bytes, pos: int) -> tuple[str, int]:
    parts, end, jumps = [], None, 0
    while True:
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:
            end = end or pos + 2
            pos = ((n & 0x3F) << 8) | data[pos + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("döngü")
            continue
        parts.append(data[pos + 1:pos + 1 + n].decode("utf-8", "replace"))
        pos += 1 + n
    return ".".join(parts), end or pos


def parse_dns(data: bytes) -> list[tuple[str, int, object]]:
    """(ad, tür, değer) listesi; PTR=12, TXT=16, A=1. Bozuk paket boş döner."""
    out: list[tuple[str, int, object]] = []
    try:
        qd, an, ns, ar = struct.unpack(">4H", data[4:12])
        pos = 12
        for _ in range(qd):
            pos = _name(data, pos)[1] + 4
        for _ in range(min(an + ns + ar, 200)):
            name, pos = _name(data, pos)
            rtype, _cls, _ttl, length = struct.unpack(">2HIH", data[pos:pos + 10])
            pos += 10
            if rtype == 12:
                out.append((name, 12, _name(data, pos)[0]))
            elif rtype == 1 and length == 4:
                out.append((name, 1, socket.inet_ntoa(data[pos:pos + 4])))
            elif rtype == 16:
                txt, i = {}, pos
                while i < pos + length:
                    k, _, v = data[i + 1:i + 1 + data[i]].decode("utf-8", "replace").partition("=")
                    if k:
                        txt[k.lower()] = v
                    i += 1 + data[i]
                out.append((name, 16, txt))
            pos += length
    except (IndexError, struct.error, ValueError, OSError):
        pass
    return out


def _collect(sock: socket.socket, seconds: float) -> list[tuple[str, bytes]]:
    out, end = [], time.time() + seconds
    while time.time() < end and len(out) < 600:
        sock.settimeout(max(0.05, end - time.time()))
        try:
            data, (ip, _port) = sock.recvfrom(9000)
        except TimeoutError:
            break
        except OSError:  # Windows: ulaşılamayan adresten dönen ICMP
            continue
        out.append((ip, data))
    return out


def _udp(local_ip: str) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:
        s.bind((local_ip, 0))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
    except OSError:
        s.bind(("", 0))
    return s


def mdns(ips: list[str], local_ip: str, seconds: float = 2.5) -> dict[str, dict]:
    found: dict[str, dict] = {}
    with _udp(local_ip) as s:
        queries = [dns_query(f"{x}.local") for x in SERVICES]
        queries += [dns_query(".".join(reversed(ip.split("."))) + ".in-addr.arpa") for ip in ips]
        for q in queries:
            try:
                s.sendto(q, ("224.0.0.251", 5353))
            except OSError:
                pass
        for ip, data in _collect(s, seconds):
            d = found.setdefault(ip, {"services": set(), "txt": {}, "names": [], "host": ""})
            for name, rtype, value in parse_dns(data):
                if rtype == 12 and name.endswith("in-addr.arpa"):
                    d["host"] = value.removesuffix(".local")
                elif rtype == 12:
                    m = re.search(r"(_[\w-]+)\._(tcp|udp)", f"{name} {value}" if "_services" not in name else value)
                    if m:
                        d["services"].add(m.group(1))
                    if "_services" not in name and "._" in value:
                        d["names"].append(value.split("._")[0])
                elif rtype == 16:
                    d["txt"].update(value)
                elif rtype == 1 and value == ip:
                    d["host"] = d["host"] or name.removesuffix(".local")
    return found


# ---------------------------------------------------------------- SSDP / UPnP
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_web = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _fetch(url: str, ip: str) -> str:
    """Yalnızca cihazın kendi adresinden okur (başka yere yönlendirilemez)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "http" or u.hostname != ip:
        return ""
    try:
        with _web.open(url, timeout=2) as r:
            return r.read(65536).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def upnp_fields(xml: str) -> dict:
    out = {}
    for key, tag in (("name", "friendlyName"), ("brand", "manufacturer"), ("model", "modelName"),
                     ("model_no", "modelNumber"), ("kind", "deviceType")):
        m = re.search(rf"<{tag}>([^<]{{1,120}})</{tag}>", xml)
        if m:
            out[key] = clean(html.unescape(m.group(1)), 80)
    return out


def best_description(found: list[dict]) -> dict:
    """Modem birkaç kimlik yayınlar (medya paylaşımı vb.); ağ geçidi tanımı yeğlenir."""
    found = [f for f in found if f]
    return next((f for f in found if re.search("InternetGatewayDevice|WLANAccessPoint", f.get("kind", ""))), found[0] if found else {})


def ssdp(local_ip: str, seconds: float = 3.0) -> dict[str, dict]:
    msg = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\nST: ssdp:all\r\n\r\n').encode()
    urls: dict[str, list[str]] = {}
    with _udp(local_ip) as s:
        try:
            s.sendto(msg, ("239.255.255.250", 1900))
        except OSError:
            return {}
        for ip, data in _collect(s, seconds):
            text = data.decode("utf-8", "replace")
            m = re.search(r"^location:\s*(\S+)", text, re.I | re.M)
            if m and m.group(1) not in urls.setdefault(ip, []):
                urls[ip].append(m.group(1))

    def describe(ip: str) -> dict:
        return best_description([upnp_fields(_fetch(url, ip)) for url in urls[ip][:6]])
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        return dict(zip(urls, ex.map(describe, urls)))


# ---------------------------------------------------------------- NetBIOS, kapılar, web başlığı
def parse_netbios(data: bytes) -> str:
    try:
        count = data[56]
        for i in range(count):
            entry = data[57 + 18 * i:75 + 18 * i]
            if entry[15] == 0 and not entry[16] & 0x80:  # tekil bilgisayar adı
                return clean(entry[:15].decode("ascii", "replace"), 15)
    except IndexError:
        pass
    return ""


def netbios(ips: list[str], local_ip: str, seconds: float = 1.2) -> dict[str, str]:
    q = struct.pack(">6H", 1, 0, 1, 0, 0, 0) + b"\x20CK" + b"A" * 30 + b"\x00" + struct.pack(">2H", 0x21, 1)
    with _udp(local_ip) as s:
        for ip in ips:
            try:
                s.sendto(q, (ip, 137))
            except OSError:
                pass
        return {ip: n for ip, data in _collect(s, seconds) if (n := parse_netbios(data))}


def open_ports(ip: str) -> list[int]:
    def one(port):
        with socket.socket() as s:
            s.settimeout(0.6)
            return port if s.connect_ex((ip, port)) == 0 else None
    with cf.ThreadPoolExecutor(max_workers=len(PORTS)) as ex:
        return [p for p in ex.map(one, PORTS) if p]


def page_title(ip: str, ports: list[int]) -> str:
    for p in (80, 8080):
        if p in ports:
            m = re.search(r"<title[^>]*>([^<]{2,80})</title>", _fetch(f"http://{ip}:{p}/", ip), re.I)
            if m:
                return clean(html.unescape(m.group(1)))
    return ""


# ---------------------------------------------------------------- birleştirme
def combine(m: dict, u: dict, nb: str, ports: list[int], title: str) -> dict:
    """Kaynakları tek kayda indirger. Alanlar: name, brand, model, type, os, services."""
    txt, sv = m.get("txt", {}), m.get("services", set())
    out = {"name": "", "brand": "", "model": "", "type": "", "os": ""}
    apple_model = txt.get("model", "") if re.match(r"(iPhone|iPad|Mac|AppleTV|AudioAccessory|Watch)", txt.get("model", "")) else txt.get("am", "")
    out["name"] = txt.get("fn") or u.get("name") or (m.get("names") or [""])[0] or m.get("host", "") or nb
    if "_googlecast" in sv and not txt.get("fn"):
        out["name"] = u.get("name") or m.get("host", "")
    out["name"] = re.sub(r"^[0-9A-Fa-f]{12}@", "", out["name"])
    out["model"] = txt.get("md") or txt.get("ty") or apple_model or " ".join(dict.fromkeys(x for x in (u.get("model"), u.get("model_no")) if x))
    out["brand"] = u.get("brand") or txt.get("usb_mfg") or txt.get("manufacturer", "")
    if apple_model:
        out["brand"] = "Apple"
    kind = u.get("kind", "")
    apple = next((t for k, t in APPLE.items() if apple_model.startswith(k)), "")
    if apple:
        out["type"] = apple
    elif sv & {"_ipp", "_printer", "_pdl-datastream"} or 9100 in ports or "Printer" in kind:
        out["type"] = "Yazıcı"
    elif sv & {"_googlecast", "_androidtvremote2", "_airplay", "_amzn-wplay"} or "MediaRenderer" in kind or 8009 in ports:
        out["type"] = "TV / Medya"
    elif "InternetGatewayDevice" in kind or "WLANAccessPoint" in kind:
        out["type"] = "Modem / Ağ"
    elif re.search(r"PlayStation|Xbox|Nintendo", f"{out['name']} {out['model']} {out['brand']}", re.I):
        out["type"] = "Oyun Konsolu"
    elif sv & {"_hap", "_miio"} or 554 in ports:
        out["type"] = "Akıllı Ev"
    elif 62078 in ports:
        out["type"] = "Telefon"
    elif nb or 3389 in ports or 445 in ports or sv & {"_workstation", "_smb"}:
        out["type"] = "Bilgisayar"
    if (nb or 3389 in ports) and out["type"] != "Modem / Ağ":
        out["os"] = "Windows"
    elif apple in ("Telefon", "Tablet") or 62078 in ports:
        out["os"] = "iOS / iPadOS"
    elif apple == "Bilgisayar":
        out["os"] = "macOS"
    elif "_androidtvremote2" in sv:
        out["os"] = "Android TV"
    out = {k: clean(v) for k, v in out.items()}
    out["title"] = title
    out["services"] = [PORTS[p] for p in ports]
    return out


def identify(ips: list[str], local_ip: str) -> dict[str, dict]:
    ips = [i for i in ips if i and ipaddress.ip_address(i).is_private][:64]
    if not ips:
        return {}
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        fm, fu, fn = ex.submit(mdns, ips, local_ip), ex.submit(ssdp, local_ip), ex.submit(netbios, ips, local_ip)
        ports = dict(zip(ips, ex.map(open_ports, ips)))
        titles = dict(zip(ips, ex.map(lambda i: page_title(i, ports[i]), ips)))
        m, u, n = fm.result(), fu.result(), fn.result()
    return {ip: combine(m.get(ip, {}), u.get(ip, {}), n.get(ip, ""), ports[ip], titles[ip]) for ip in ips}
