"""Yapay zekâ yorumu: kullanıcının kendi API anahtarıyla ölçümü yorumlar.

Gönderilen: yalnızca ölçüm sayıları ve plan başlıkları. Ağ adı, IP, MAC ve cihaz adları gönderilmez.
Anahtar Windows'ta kullanıcı hesabına bağlı şifrelenir (DPAPI) ve arayüze hiçbir zaman geri verilmez.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import urllib.error
import urllib.request

import anthropic

CLAUDE_MODEL = "claude-opus-5-6"
GEMINI_MODEL = "gemini-flash-latest"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"

SYSTEM = """Ev internetini hızlandırmaya yardım eden bir ağ uzmanısın. Sana TP-Link EX20v modemli bir evde bilgisayardan \
yapılmış tek bir ölçüm ve kurallarla hazırlanmış iş listesi verilecek. Teknik bilgisi olmayan ev sahibine Türkçe yaz.

Yanıtın üç kısa bölüm olsun: Durum (en çok 3 cümle), Önce şunu yapın (tek iş, neden ve nasıl), Sonra (en çok 3 madde).
Başlıkları düz satır olarak yaz, Markdown işareti kullanma. Toplam 180 kelimeyi geçme.
Yalnızca verilen sayılara dayan. Ölçümün desteklemediği şeyi söyleme; tek ölçümün yanıltabileceği yerde bunu belirt.
null olan değer ölçülememiştir. İş listesindeki bir öneri sana yanlış geliyorsa nedenini söyle."""


class AIError(Exception):
    pass


# ---------------------------------------------------------------- anahtar saklama
class _Blob(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint32), ("p", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise AIError("Anahtar şifrelenemedi" if protect else "Kayıtlı anahtar okunamadı, yeniden girin")
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        ctypes.windll.kernel32.LocalFree(out.p)


def seal(key: str) -> str:
    return "dp:" + base64.b64encode(_dpapi(key.encode(), True)).decode() if os.name == "nt" else "tx:" + key


def unseal(v: str) -> str:
    return _dpapi(base64.b64decode(v[3:]), False).decode() if v.startswith("dp:") else v[3:]


def provider(key: str) -> str:
    if key.startswith("sk-ant-"):
        return "claude"
    if key.startswith("sk-"):
        raise AIError("Bu bir OpenAI anahtarı. Claude ya da Gemini anahtarı girin.")
    return "gemini"


# ---------------------------------------------------------------- istekler
def _claude(key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=key, timeout=85, max_retries=0)


def _claude_call(fn):
    try:
        return fn()
    except anthropic.AuthenticationError as e:
        raise AIError("Claude anahtarı geçersiz") from e
    except anthropic.PermissionDeniedError as e:
        raise AIError("Bu anahtarın yetkisi yok") from e
    except anthropic.RateLimitError as e:
        raise AIError("İstek sınırına ulaşıldı, biraz sonra deneyin") from e
    except anthropic.APIStatusError as e:
        low = "credit balance" in str(e)
        raise AIError("Claude hesabında bakiye yok" if low else f"Claude hatası ({e.status_code})") from e
    except anthropic.APIConnectionError as e:
        raise AIError("Claude'a ulaşılamadı") from e


def _gemini(path: str, key: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(GEMINI + path, data=json.dumps(body).encode() if body else None,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=80) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403) and not body:
            raise AIError("Gemini anahtarı geçersiz") from e
        raise AIError("Gemini kotası doldu, biraz sonra deneyin" if e.code == 429 else f"Gemini hatası ({e.code})") from e
    except (OSError, ValueError) as e:
        raise AIError("Gemini'ye ulaşılamadı") from e


def check(key: str) -> str:
    """Anahtarı ücretsiz bir istekle (model listesi) sınar, sağlayıcıyı döndürür."""
    p = provider(key)
    if p == "claude":
        _claude_call(lambda: _claude(key).models.list(limit=1))
    else:
        _gemini("?pageSize=1", key)
    return p


def payload(run: dict) -> str:
    m = run["m"]
    return json.dumps({"paket_indirme_mbps": run.get("plan_down") or None, "olcum": {k: v for k, v in m.items() if k != "errors"},
                       "is_listesi": [{"baslik": a["title"], "kanit": a["why"]} for a in run["plan"]]}, ensure_ascii=False)


def comment(key: str, run: dict) -> str:
    return ask(key, SYSTEM, payload(run))


def ask(key: str, system: str, text: str) -> str:
    if provider(key) == "claude":
        r = _claude_call(lambda: _claude(key).beta.messages.create(
            model=CLAUDE_MODEL, max_tokens=16000, system=system, output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": text}]))
        if r.stop_reason == "refusal":
            raise AIError("Claude bu isteği yanıtlamadı")
        out = "".join(b.text for b in r.content if b.type == "text")
    else:
        r = _gemini(f"/{GEMINI_MODEL}:generateContent", key, {
            "systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": text}]}]})
        parts = ((r.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        out = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not out.strip():
        raise AIError("Yapay zekâ boş yanıt verdi, yeniden deneyin")
    return out.strip()
