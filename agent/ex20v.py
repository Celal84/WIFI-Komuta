"""Klasik web girişli TP-Link modem (TR EX20v): parolasız yoklama, güvenli giriş, bağlantı sınaması.

Giriş akışı modemin kendi sayfasıyla aynıdır: getParm → /cgi/login → yanıttaki $.ret → /cgi/info → belirteç.
"""
from __future__ import annotations

import base64
import re
import time
import urllib.request
from binascii import hexlify

from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA
from requests import Session
from tplinkrouterc6u.client.mr200 import TPLinkMR200Client

TIMEOUT = 10
# Sınamada salt okunur sorulan nesneler: (ad, işlem: 1=al, 5=listele)
PROBES = (("IGD_DEV_INFO", 1), ("LAN_HOST_ENTRY", 5), ("LAN_WLAN", 5), ("DEV2_DEV_INFO", 1),
          ("DEV2_HOST_ENTRY", 5), ("DEV2_ADT_WIFI_COMMON", 5), ("DEV2_ADT_LAN", 5), ("DEV2_ADT_WAN", 5))


class Refused(Exception):
    def __init__(self, ret):
        super().__init__(f"ret={ret}")
        self.ret = ret


class TokenMissing(Exception):
    def __init__(self, trace: dict | None = None, page: str = ""):
        super().__init__("token")
        self.trace, self.page = trace or {}, page


# Modem, tarayıcıya benzemeyen istekte belirteçsiz sayfa verebiliyor
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "tr-TR,tr;q=0.9"}
TOKEN = re.compile(r"""\btoken\s*=\s*["']([0-9A-Za-z]{6,})["']""")


def _number(name: str, text: str) -> int:
    m = re.search(rf"var {name}\s*=\s*(\d+)", text)
    return int(m.group(1)) if m else 0


def _fetch(url: str, referer: str, post: bool) -> str:
    req = urllib.request.Request(url, method="POST" if post else "GET", headers={"Referer": referer + "/"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=TIMEOUT) as r:
        return r.read(60000).decode("utf-8", "replace")


def probe(host: str) -> dict:
    """Parola göndermeden: erişim, giriş yöntemi, hatalı deneme sayısı, açık oturum."""
    out = {"reachable": False, "web": False, "tries": 0, "wait": 0, "logged": False}
    try:
        page = _fetch(host + "/", host, False)
    except Exception:  # noqa: BLE001
        return out
    out["reachable"] = True
    out["tries"] = _number("authTimes", page)
    if out["tries"] >= 5:
        out["wait"] = max(0, 600 - _number("forbidTime", page))
    try:
        out["web"] = 'var nn="' in _fetch(host + "/cgi/getParm", host, True)
        if out["web"]:
            out["logged"] = _number("isLogined", _fetch(host + "/cgi/getBusy", host, True)) == 1
    except Exception:  # noqa: BLE001
        pass
    return out


class _Session(Session):
    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", TIMEOUT)
        return super().request(*args, **kwargs)


class EX20vClient(TPLinkMR200Client):
    def __init__(self, host: str, password: str, username: str = "admin", **kwargs):
        super().__init__(host, password, username, **kwargs)
        self.req = _Session()

    def _get_params(self, retry: bool = False) -> None:
        # Kütüphaneninki ikinci deneme başarılı olsa da hata fırlatır; bu yüzden yeniden yazıldı
        self.req.headers = {"referer": self.host + "/", "origin": self.host}
        found = dict(re.findall(r'var (nn|ee)="([0-9A-Fa-f]+)"', self.req.get(self.host + "/cgi/getParm").text))
        self._nn, self._ee = int(found["nn"], 16), int(found["ee"], 16)

    def authorize(self) -> None:
        self._get_params()
        cipher = PKCS1_v1_5.new(RSA.construct((self._nn, self._ee)))
        enc = lambda b: hexlify(cipher.encrypt(b)).decode()  # noqa: E731
        name, pw = enc(self.username.encode()), enc(base64.b64encode(self.password.encode()))
        r = self.req.post(f"{self.host}/cgi/login?UserName={name}&Passwd={pw}&Action=1&LoginStatus=0")
        m = re.search(r"\$\.ret=(-?\d+)", r.text)
        if not m or int(m.group(1)) != 0:
            raise Refused(int(m.group(1)) if m else None)
        info = self.req.post(f"{self.host}/cgi/info")
        token = None
        for attempt, path in enumerate(("/", "/", "/index.htm")):
            if attempt:
                time.sleep(1)
            # Tarayıcının sayfa yenilemesi gibi: Origin yok
            page = self.req.get(self.host + path, headers={**BROWSER, "origin": None})
            token = TOKEN.search(page.text)
            if token:
                break
        if not token:
            # Sınama izi: yalnız durum kodları, uzunluklar ve çerez ADLARI; hiçbir değer yazılmaz
            ret = re.search(r"\$\.ret=(-?\d+)", info.text)
            raise TokenMissing({"login_http": r.status_code, "login_cookies": sorted(r.cookies.keys()),
                                "session_cookies": sorted(self.req.cookies.keys()), "info_http": info.status_code,
                                "info_ret": ret and int(ret.group(1)), "page_http": page.status_code, "page_len": len(page.text),
                                "page_token_words": len(re.findall("token", page.text, re.I)),
                                "page_is_login": "PCSubWin" in page.text,
                                "page_vars": sorted(set(re.findall(r"\bvar (\w+)\s*=", page.text)))[:60]},
                               self.scrub(page.text))
        self.req.headers["TokenID"] = token.group(1)

    def scrub(self, page: str) -> str:
        """Girişten sonra gelen sayfa, incelenebilsin diye; parola, kullanıcı bilgisi ve uzun anahtar benzeri diziler silinir."""
        for secret in (self.password, base64.b64encode(self.password.encode()).decode(), *self.req.cookies.values()):
            if secret:
                page = page.replace(secret, "***")
        return re.sub(r"""(["'])[A-Za-z0-9+/=_-]{12,}(["'])""", r"\1***\2", page)[:40000]

    def diagnose(self) -> list:
        """Hangi nesneler okunuyor? Yalnızca hata kodu, kayıt sayısı ve alan ADLARI; değer yok."""
        out = []
        for oid, kind in PROBES:
            try:
                r = self.req.post(f"{self.host}/cgi?{kind}", data=f"[{oid}#0,0,0,0,0,0#0,0,0,0,0,0]0,0\r\n\r\n")
                text = r.text
                out.append({"oid": oid, "http": r.status_code,
                            "error": [int(x) for x in re.findall(r"\[error\](\d+)", text)],
                            "count": len(re.findall(r"^\[\d+,", text, re.M)),
                            "fields": sorted(set(re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)=", text, re.M)))})
            except Exception as e:  # noqa: BLE001
                out.append({"oid": oid, "exception": type(e).__name__})
        return out
