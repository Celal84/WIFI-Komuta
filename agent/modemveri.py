"""TR EX20v veri nesneleri (IGD): yalnızca adı yazılan alanlar istenir; Wi-Fi parolası hiç okunmaz."""
from __future__ import annotations

import re

GET, SET, LIST, OP = 1, 2, 5, 7
ZERO = "0,0,0,0,0,0"
HOST_ATTRS = ("hostName", "IPAddress", "MACAddress", "active", "interfaceType", "layer2Interface", "X_TP_LanConnType",
              "X_TP_WlConnType", "X_TP_WlConnBand", "X_TP_Rssi", "X_TP_RxRate", "X_TP_TxRate")
WLAN_ATTRS = ("name", "SSID", "enable", "X_TP_Band", "channel", "autoChannelEnable", "X_TP_Bandwidth", "standard",
              "totalAssociations", "BSSID")
INFO_ATTRS = ("modelName", "hardwareVersion", "softwareVersion", "upTime")
WAN_ATTRS = ("enable", "connectionStatus", "externalIPAddress", "uptime", "name")
DSL_ATTRS = ("status", "downstreamCurrRate", "upstreamCurrRate", "downstreamNoiseMargin", "upstreamNoiseMargin",
             "downstreamAttenuation", "upstreamAttenuation", "CRCErrors")
_HEAD = re.compile(r"^\[(\d+(?:,\d+){5})\](\d+)\s*$")


class ModemError(Exception):
    pass


def body(oid: str, stack: str = ZERO, attrs: tuple | list = ()) -> str:
    lines = "".join(f"{a}\r\n" for a in attrs)
    return f"[{oid}#{stack}#{ZERO}]0,{len(attrs)}\r\n{lines}"


def parse(text: str) -> list[dict]:
    """Yanıttaki kayıtlar; her birinde '_stack' (kaydın adresi). Hata kodu sıfır değilse ModemError."""
    rows: list[dict] = []
    for line in text.splitlines():
        head = _HEAD.match(line)
        if head:
            rows.append({"_stack": head.group(1)})
        elif line.startswith("[error]"):
            if line[7:].strip() != "0":
                raise ModemError(f"Modem hata kodu {line[7:].strip()}")
        elif "=" in line and rows:
            k, v = line.split("=", 1)
            rows[-1][k] = v
    return rows


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def band_of(text: str) -> str | None:
    t = (text or "").lower()
    return "5g" if t.startswith("5") else "2g" if t.startswith("2") else None


def wlans(rows: list[dict]) -> list[dict]:
    """Her banttaki ilk yayın ana ağ, ikincisi misafir ağıdır."""
    out, seen = [], {}
    for r in sorted(rows, key=lambda r: tuple(int(x) for x in r["_stack"].split(","))):
        band = band_of(r.get("X_TP_Band", ""))
        if not band:
            continue
        n = seen[band] = seen.get(band, 0) + 1
        key = f"host_{band}" if n == 1 else f"guest_{band}" if n == 2 else None
        out.append({"key": key, "stack": r["_stack"], "ssid": r.get("SSID", ""), "enabled": r.get("enable") == "1",
                    "channel": _int(r.get("channel")), "auto_channel": r.get("autoChannelEnable") == "1",
                    "width": r.get("X_TP_Bandwidth"), "clients": _int(r.get("totalAssociations"))})
    return out


def device(r: dict, bands: dict | None = None) -> dict | None:
    """bands: WLANConfiguration numarası → '2g'/'5g' (bu modem cihazın bandını yalnız böyle belirtiyor)."""
    mac = (r.get("MACAddress") or "").replace("-", ":").lower()
    if len(mac) != 17 or r.get("active") == "0":
        return None
    hint = " ".join(r.get(k, "") for k in ("interfaceType", "X_TP_LanConnType", "X_TP_WlConnType", "X_TP_WlConnBand", "layer2Interface")).lower()
    wireless = "802.11" in hint or "wlan" in hint or "wi-fi" in hint
    link = re.search(r"WLANConfiguration\.(\d+)", r.get("layer2Interface", ""))
    band = (bands or {}).get(link.group(1)) if link else band_of(r.get("X_TP_WlConnBand", ""))
    if not band and wireless:
        band = "5g" if "5g" in hint else "2g" if "2.4" in hint else None
    kind = f"host_{band}" if band else "" if wireless else "wired" if "ethernet" in hint else ""
    rssi = _int(r.get("X_TP_Rssi"))
    return {"mac": mac, "ip": r.get("IPAddress", ""), "hostname": r.get("hostName", ""), "type": kind,
            "signal": rssi if rssi and rssi < 0 else None, "active": True,
            "down_speed": _int(r.get("X_TP_RxRate")) or None, "up_speed": _int(r.get("X_TP_TxRate")) or None}


class Modem:
    """EX20vClient ile karışım: self.req oturumu açık olmalı."""

    def cgi(self, kind: int, oid: str, stack: str = ZERO, attrs=()) -> list[dict]:
        r = self.req.post(f"{self.host}/cgi?{kind}", data=body(oid, stack, attrs))
        if r.status_code != 200:
            raise ModemError(f"Modem yanıtı {r.status_code}")
        r.encoding = "utf-8"
        return parse(r.text)

    def _try(self, kind: int, oid: str, attrs) -> list[dict]:
        try:
            return self.cgi(kind, oid, attrs=attrs)
        except ModemError:
            return []

    def read(self) -> dict:
        rows = self.cgi(LIST, "LAN_WLAN", attrs=WLAN_ATTRS)
        nets = wlans(rows)
        # Yayının numarası kaydın adresindeki ikinci sayıdır: [1,N,0,0,0,0]
        bands = {r["_stack"].split(",")[1]: band_of(r.get("X_TP_Band", "")) for r in rows}
        hosts = [d for d in (device(h, bands) for h in self.cgi(LIST, "LAN_HOST_ENTRY", attrs=HOST_ATTRS)) if d]
        info = (self._try(GET, "IGD_DEV_INFO", INFO_ATTRS) or [{}])[0]
        wan = next((w for oid in ("WAN_PPP_CONN", "WAN_IP_CONN") for w in self._try(LIST, oid, WAN_ATTRS)
                    if w.get("connectionStatus") == "Connected"), {})
        dsl = next((d for d in self._try(LIST, "WAN_DSL_INTF_CFG", DSL_ATTRS) if d.get("status") == "Up"), None)
        wifi_n, wired_n = sum(d["type"].startswith(("host", "guest")) for d in hosts), sum(d["type"] == "wired" for d in hosts)
        return {
            "client": type(self).__name__,
            "firmware": {"model": info.get("modelName"), "hardware": info.get("hardwareVersion"),
                         "firmware": info.get("softwareVersion")},
            "uptime": _int(info.get("upTime")), "wan_ip": wan.get("externalIPAddress"), "lan_ip": None,
            "wan_uptime": _int(wan.get("uptime")), "conn_type": wan.get("name"), "cpu": None, "mem": None,
            "clients_total": len(hosts), "wifi_clients": wifi_n, "wired_clients": wired_n, "guest_clients": 0,
            "wifi": {n["key"]: n["enabled"] for n in nets if n["key"]},
            "wlan": [{k: v for k, v in n.items() if k != "stack"} for n in nets if n["key"]],
            "dsl": dsl and {"down": _int(dsl.get("downstreamCurrRate")), "up": _int(dsl.get("upstreamCurrRate")),
                            "snr_down": _int(dsl.get("downstreamNoiseMargin")), "att_down": _int(dsl.get("downstreamAttenuation")),
                            "crc": _int(dsl.get("CRCErrors"))},
            "devices": hosts, "can_block": False,
        }

    def switch_wifi(self, key: str, enable: bool) -> None:
        net = next((n for n in wlans(self.cgi(LIST, "LAN_WLAN", attrs=WLAN_ATTRS)) if n["key"] == key), None)
        if not net:
            raise ModemError("Bu ağ modemde bulunamadı")
        self.cgi(SET, "LAN_WLAN", net["stack"], (f"enable={int(enable)}",))

    def restart(self) -> None:
        self.cgi(OP, "ACT_REBOOT")
