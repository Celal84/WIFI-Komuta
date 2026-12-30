"""Ağ denemeleri ve Hızlandırma Planı: evdeki bilgisayardan ölçer, sorunun yerini bulur, işleri sıralar."""
from __future__ import annotations

import os
import statistics
import threading
import time
import urllib.request

import netutil

HOST = "https://speed.cloudflare.com"
UA = {"User-Agent": "Mozilla/5.0 (ev ag testi)"}
WARMUP, DOWN_SEC, UP_SEC, THREADS = 2.0, 9.0, 8.0, 6


# ---------------------------------------------------------------- ölçüm
def _pings(host: str, stop: threading.Event, out: list, sent: list) -> None:
    while not stop.is_set():
        r = netutil.ping(host, 1)
        sent.append(1)
        if r["received"]:
            out.append(r["avg"])
        stop.wait(0.25)


def _load(worker, seconds: float, gateway: str) -> dict:
    """Hattı doldururken hızı ve yük altındaki gecikmeyi birlikte ölçer."""
    stop, lock, total, errors = threading.Event(), threading.Lock(), [0], []

    def add(n: int) -> None:
        with lock:
            total[0] += n

    def guard() -> None:
        while not stop.is_set():
            try:
                worker(stop, add)
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
                if stop.wait(0.5) or len(errors) > 20:
                    return

    net, gw, ns, gs = [], [], [], []
    ts = [threading.Thread(target=guard, daemon=True) for _ in range(THREADS)]
    for t in ts:
        t.start()
    time.sleep(WARMUP)
    ps = [threading.Thread(target=_pings, args=a, daemon=True) for a in (("1.1.1.1", stop, net, ns), (gateway, stop, gw, gs))]
    for t in ps:
        t.start()
    b0, t0 = total[0], time.perf_counter()
    time.sleep(seconds - WARMUP)
    b1, t1 = total[0], time.perf_counter()
    stop.set()
    for t in ps:
        t.join(4)
    mbps = (b1 - b0) * 8 / (t1 - t0) / 1e6
    if mbps <= 0:
        raise RuntimeError(errors[-1] if errors else "veri alınamadı")
    med = lambda v: round(statistics.median(v), 1) if len(v) >= 3 else None  # noqa: E731
    return {"mbps": round(mbps, 1), "ping": med(net), "gw_ping": med(gw)}


def _down(stop, add) -> None:
    req = urllib.request.Request(f"{HOST}/__down?bytes=50000000", headers=UA)
    with urllib.request.urlopen(req, timeout=10) as r:
        while not stop.is_set():
            b = r.read(65536)
            if not b:
                return
            add(len(b))


_BLOCK = os.urandom(65536)


def _up(stop, add) -> None:
    size = 64 * len(_BLOCK)

    def body():
        for _ in range(64):
            if stop.is_set():
                raise ConnectionAbortedError("bitti")
            yield _BLOCK
            add(len(_BLOCK))
    req = urllib.request.Request(f"{HOST}/__up", data=body(), method="POST",
                                 headers={**UA, "Content-Length": str(size), "Content-Type": "application/octet-stream"})
    urllib.request.urlopen(req, timeout=15).read()


def measure(gateway: str, wifi: dict | None, outages: list[dict], step) -> dict:
    """wifi: /api/wifi çıktısı ya da None (kablolu). Hata veren ölçüm None kalır, uydurulmaz."""
    m: dict = {"errors": []}

    def do(label: str, fn):
        step(label)
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            m["errors"].append(f"{label}: {e}")
            return None

    gw = do("Modeme bağlantı ölçülüyor", lambda: netutil.ping(gateway, 15)) or {}
    net = do("İnternet tepki süresi ölçülüyor", lambda: netutil.ping("1.1.1.1", 15)) or {}
    m |= {"gw_ping": gw.get("avg"), "gw_jitter": gw.get("jitter"), "gw_loss": gw.get("loss") if gw.get("received") else None,
          "ping": net.get("avg"), "jitter": net.get("jitter"), "loss": net.get("loss") if net.get("received") else None}
    dns = do("DNS karşılaştırılıyor", netutil.dns_benchmark) or []
    m["dns"] = [{"name": "Mevcut DNS" if d.get("current") else d["name"], "current": bool(d.get("current")), "median": d["median"]} for d in dns]
    d = do("İndirme hızı ölçülüyor", lambda: _load(_down, DOWN_SEC, gateway)) or {}
    u = do("Yükleme hızı ölçülüyor", lambda: _load(_up, UP_SEC, gateway)) or {}
    m |= {"down": d.get("mbps"), "down_ping": d.get("ping"), "down_gw_ping": d.get("gw_ping"),
          "up": u.get("mbps"), "up_ping": u.get("ping"), "up_gw_ping": u.get("gw_ping")}
    m["wifi"] = wifi_facts(wifi)
    m["outages"] = {c: sum(o["cause"] == c for o in outages) for c in ("hat", "modem")}
    return m


def wifi_facts(w: dict | None) -> dict | None:
    if not w:
        return None
    i, nets = w["interface"], w["networks"]
    mine = [n for n in nets if n["ssid"] == i.get("ssid")]
    out = {"band": i.get("band"), "channel": i.get("channel"), "signal": i.get("signal"), "link": i.get("rx"),
           "radio": i.get("radio"), "own_5g": any(n["band"] == "5" for n in mine),
           "ap_ax": any("ax" in (n.get("radio") or "") or "be" in (n.get("radio") or "") for n in mine), "ch24": None, "best24": None, "rivals24": 0}
    ap24 = max((n for n in mine if n["band"] == "2.4"), key=lambda n: n.get("signal") or 0, default=None)
    if ap24 and ap24.get("channel"):
        near = lambda ch: sum(1 for n in nets if n["band"] == "2.4" and n["ssid"] != i.get("ssid")  # noqa: E731
                              and (n.get("signal") or 0) >= 30 and abs((n.get("channel") or 99) - ch) < 5)
        best = min((1, 6, 11), key=near)
        out |= {"ch24": ap24["channel"], "best24": best, "rivals24": near(ap24["channel"]), "best_rivals24": near(best)}
    return out


# ---------------------------------------------------------------- plan
def n(v: float, d: int = 0) -> str:
    return f"{v:.{d}f}".replace(".", ",")


def build_plan(m: dict, plan_down: float = 0) -> list[dict]:
    """Ölçüme dayanan işleri etkiye göre sıralar. Her işin kanıtı (why) ölçülen sayıdır."""
    acts: list[dict] = []

    def add(rank, id_, title, why, steps, where, guide=None):
        acts.append({"id": id_, "rank": rank, "title": title, "why": why, "steps": steps, "where": where, "guide": guide})

    w, down, up = m.get("wifi"), m.get("down"), m.get("up")
    link = (w or {}).get("link")
    # Kablosuz bağlantı hızının gerçekte yarısı ile üçte ikisi arası kullanılabilir
    link_limit = bool(w and link and down and down > link * 0.45)
    short = bool(plan_down and down and down < plan_down * 0.8)

    if w and w["band"] == "2.4":
        if w["own_5g"]:
            add(95, "bant5", "Bilgisayarı 5 GHz ağına geçirin", "Bilgisayar yavaş olan 2.4 GHz bandına bağlı; aynı ağın 5 GHz yayını görünüyor.",
                ["Modemde Akıllı Bağlantı'yı (Smart Connect) kapatın.", "5 GHz ağına ayrı bir ad verin.", "Bilgisayarı ve telefonları bu ağa bağlayın."], "Modem", "kanal")
        else:
            add(80, "bant5yok", "5 GHz yayınını açın", "Bilgisayar 2.4 GHz'e bağlı ve ağınızın 5 GHz yayını görünmüyor.",
                ["Modem arayüzünde kablosuz ayarlarını açın.", "5 GHz yayınını etkinleştirin.", "Kapalı değilse bilgisayarı modeme yaklaştırın."], "Modem", "kanal")
    if w and w["signal"] is not None and w["signal"] < 60:
        add(85, "sinyal", "Wi-Fi sinyalini güçlendirin", f"Bilgisayardaki sinyal %{w['signal']} (iyi: %70 üstü).",
            ["Modemi evin ortasına, yüksek ve açık bir yere koyun.", "Metal dolap, mikrodalga ve televizyondan uzak tutun.", "Uzak oda için kablolu bağlanan bir erişim noktası ekleyin."], "Ev")
    wireless = bool(w) or m.get("path") == "wifi"
    # Ev içi bağlantı aklanmadan hat suçlanmaz: kablo ya da hızı ve sinyali okunmuş, yeterli Wi-Fi gerekir
    home_ok = m.get("path") == "kablo" or bool(w and link and (w["signal"] or 0) >= 60)
    if link_limit and w["band"] != "2.4" and (short or not plan_down):
        old = w["ap_ax"] and w["radio"] and "ax" not in w["radio"] and "be" not in w["radio"]
        why = f"Bilgisayar modeme {n(link)} Mbps ile bağlı, ölçülen indirme {n(down, 1)} Mbps. Wi-Fi'da bağlantı hızının genelde yarısı ile üçte ikisi kullanılabildiğinden sınır burası görünüyor."
        if old:
            why += f" Modem Wi-Fi 6 yayınlıyor, bilgisayarın Wi-Fi kartı eski ({w['radio']})."
        add(90, "baglanti", "Bilgisayarı kabloyla bağlayın" + (" ya da Wi-Fi kartını yenileyin" if old else ""), why,
            ["Önce bilgisayarı kabloyla modeme bağlayıp yeniden ölçün.", "Hız belirgin artarsa sınır Wi-Fi'dır: kabloyu kalıcı yapın" + (" ya da Wi-Fi 6 (AX) kart/USB adaptör takın." if old else "."),
             "Hız aynı kalırsa sınır internet hattıdır."], "Bilgisayar")
    gw_bad = (m.get("gw_loss") or 0) > 2 or (m.get("gw_ping") or 0) > 20 or (m.get("gw_jitter") or 0) > 15
    if gw_bad:
        add(82, "parazit", "Evdeki kablosuz bağlantıyı düzeltin" if wireless else "Modem ile bilgisayar arasını denetleyin",
            f"Modem ortalama {n(m['gw_ping'], 1)} ms'de yanıt veriyor, dalgalanma {n(m['gw_jitter'] or 0, 1)} ms, kayıp %{n(m['gw_loss'] or 0, 1)}. Sorun internet hattından önce, evin içinde.",
            ["Kanal önerisini uygulayın.", "Modemi yeniden başlatın.", "Aynı ölçümü modemin yanında tekrarlayın."] if wireless else ["Ağ kablosunu değiştirin.", "Modemde başka bir bağlantı noktası deneyin."], "Ev", "kanal" if wireless else None)
    if w and w.get("ch24") and w["best24"] != w["ch24"] and w["rivals24"] - w["best_rivals24"] >= 2:
        add(45, "kanal24", f"2.4 GHz kanalını {w['best24']} yapın", f"Kullandığınız {w['ch24']}. kanalda {w['rivals24']} komşu ağ var, {w['best24']}. kanalda {w['best_rivals24']}. 2.4 GHz kullanan cihazları (akıllı ev, eski telefon) etkiler.",
            ["Modemde kablosuz ayarlarını açın.", f"2.4 GHz kanalını Otomatik yerine {w['best24']} seçin.", "Kanal genişliğini 20 MHz yapıp kaydedin."], "Modem", "kanal")
    for key, name, spd in (("down", "indirirken", down), ("up", "yüklerken", up)):
        lp, idle = m.get(f"{key}_ping"), m.get("ping")
        if lp is None or idle is None or lp - idle <= 50:
            continue
        if m.get(f"{key}_gw_ping") is None or m.get("gw_ping") is None:
            continue  # gecikmenin evde mi hatta mı arttığı bilinmiyor
        rise, gwr = lp - idle, m[f"{key}_gw_ping"] - m["gw_ping"]
        if gwr > rise * 0.5:
            if not wireless or any(a["id"] == "yuk-wifi" for a in acts):
                continue
            add(70, "yuk-wifi", "Yoğunlukta takılmanın kaynağı Wi-Fi", f"Veri {name} gecikme {n(rise)} ms artıyor ve artışın {n(gwr)} ms'si bilgisayar ile modem arasında.",
                ["Oyun ve görüşme yapılan cihazı kabloyla bağlayın.", "Büyük indirmeleri 5 GHz'e bağlı cihazda yapın."], "Ev")
        else:
            lim = "İndirme" if key == "down" else "Yükleme"
            add(75 if rise > 150 else 55, f"qos-{key}", f"QoS ile {lim.lower()} sınırı koyun", f"Veri {name} gecikme {n(idle)} ms'den {n(lp)} ms'ye çıkıyor; görüşme ve oyun bu sırada takılır.",
                ["Modemde QoS menüsünü açın.", f"{lim} sınırına {n(spd * 0.9)} Mbps yazın (ölçülen hızın %90'ı).", "Kaydedip yeniden ölçün. En yüksek hız biraz düşer, takılma azalır."], "Modem", "qos")
    suspect = link_limit or gw_bad or bool(w and (w["band"] == "2.4" or (w["signal"] is not None and w["signal"] < 60)))
    if short and not suspect and not home_ok:
        add(78, "kablo-olc", "Hızı bir kez de kabloyla ölçün", f"Paketiniz {n(plan_down)} Mbps, ölçülen {n(down, 1)} Mbps. Bilgisayarın modeme bağlantı bilgisi okunamadığından yavaşlığın evde mi hatta mı olduğu belli değil.",
            ["Bilgisayarı kabloyla modeme bağlayıp yeniden ölçün.", "Hız artarsa sorun Wi-Fi'dadır.", "Hız aynı kalırsa sağlayıcıdan hat kontrolü isteyin."], "Bilgisayar")
    if short and not suspect and home_ok:
        add(78, "hat", "Servis sağlayıcıya hız kaydı açtırın", f"Paketiniz {n(plan_down)} Mbps, ölçülen {n(down, 1)} Mbps (%{n(100 * down / plan_down)}). Ev içi bağlantı bunu açıklamıyor.",
            ["Başka cihazlar indirme yapmazken bir kez daha ölçün.", "Mümkünse kabloyla ölçün; sağlayıcı bunu ister.", "Sonuç aynıysa ölçümü ve kesinti kaydını iletip hat kontrolü isteyin."], "Sağlayıcı")
    out = m.get("outages") or {}
    if out.get("hat", 0) >= 2:
        add(72, "kesinti-hat", "Hat arızası kaydı açtırın", f"Son 7 günde internet hattı {out['hat']} kez kesildi.",
            ["Ağ Nöbetçisi'nden kesinti kaydını kopyalayın.", "Servis sağlayıcıya iletip hat kontrolü isteyin."], "Sağlayıcı")
    if out.get("modem", 0) >= 3:
        add(60, "kesinti-modem", "Modem bağlantısını sağlamlaştırın", f"Son 7 günde bilgisayar modeme {out['modem']} kez ulaşamadı.",
            ["Modemin güç adaptörünü ve havalandırmasını denetleyin.", "Modem yazılımını güncelleyin.", "Bilgisayarı kabloyla bağlayıp kesintinin sürüp sürmediğine bakın."], "Ev", "guvenlik")
    cur = next((d for d in m.get("dns") or [] if d["current"] and d["median"] is not None), None)
    best = min((d for d in m.get("dns") or [] if d["median"] is not None), key=lambda d: d["median"], default=None)
    if cur and best and cur["median"] - best["median"] > 15:
        add(35, "dns", f"DNS'i {best['name']} yapın", f"Mevcut DNS {n(cur['median'])} ms, {best['name']} {n(best['median'])} ms. Siteler daha çabuk açılmaya başlar, indirme hızı değişmez.",
            ["Modemde DHCP ayarlarını açın.", "Birincil DNS'i değiştirin.", "Cihazların Wi-Fi'ını kapatıp açın."], "Modem", "dns")
    acts.sort(key=lambda a: -a["rank"])
    return acts
