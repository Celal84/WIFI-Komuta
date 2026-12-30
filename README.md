# EX20v Ağ Kontrol Merkezi

TP-Link **EX20v (AX1800)** modemli ev ağınızı **iPhone'dan** yönetmek için web uygulaması.
Tamamen Türkçe, kurulum gerektirmez; Ana Ekrana eklenince uygulama gibi açılır.

**Adres:** https://celal84.github.io/WIFI-Komuta/

## Neler yapar?

| | İnternet adresi (her yerde) | Evde, bilgisayarla eşleştirilince |
|---|:-:|:-:|
| Hız, tepki süresi ve "yoğunlukta takılma" testi | ✅ | ✅ |
| 0–100 ağ sağlık puanı ve sade Türkçe öneriler | ✅ | ✅ |
| Modem ayar rehberi (kanal, DNS, QoS hesaplayıcı) | ✅ | ✅ |
| Test geçmişi ve öncesi/sonrası karşılaştırma | ✅ | ✅ |
| Bağlı cihazlar, bilinmeyen cihaz uyarısı, "Bu kimin?" ile tanıtma | — | ✅ |
| **Hızlandırma Planı:** ağı ölçer, darboğazı bulur, yapılacak işleri sıralar; isteğe bağlı yapay zekâ yorumu | — | ✅ |
| **Ağ Nöbetçisi:** internet kesintilerini saatiyle kaydeder, yeni cihazı bildirir | — | ✅ |
| **Modem kontrolü:** Wi-Fi ve misafir ağını aç/kapat, yeniden başlat | — | ✅ |
| **Ağ Doktoru + Tek Tuşla Optimize:** sorunları bulur, güvenli olanları otomatik uygular | kısmi (rehber) | ✅ |
| **Varsayılan şifreyle modem girişi** (markaya göre) | — | ✅ |
| **DNS karşılaştırması** | ✅ (tarayıcıdan DoH) | ✅ |
| **Modem şifre yardımı** (markaya göre yaygın şifreler) | ✅ (liste) | ✅ (otomatik dener) |
| Wi-Fi kanal analizi (en boş kanal) | — | ✅ |

## iPhone'da kullanım

### 1. Yalnızca hız testi (hemen)
1. Safari'de https://celal84.github.io/WIFI-Komuta/ adresini açın.
2. **Paylaş → Ana Ekrana Ekle** deyin.

### 2. Tam kontrol (evdeyken)
Tarayıcılar, güvenlik gereği bir internet sitesinin evdeki modeme doğrudan erişmesine izin vermez.
Bu yüzden evdeki Windows bilgisayarda küçük bir yardımcı program çalışır ve telefon onun üzerinden bağlanır.

1. Bilgisayarda [son sürüm](https://github.com/Celal84/WIFI-Komuta/releases/latest) sayfasından **`Ag_Kontrol_Merkezi_Kurulum_v….exe`** dosyasını indirip çalıştırın.
   Python gerekmez, yönetici izni istemez. Windows "bilinmeyen yayıncı" uyarısı verirse **Ek bilgi → Yine de çalıştır** deyin
   (program imzalı değildir).
2. **Ağ Kontrol Merkezi** kendi penceresinde açılır. Windows Güvenlik Duvarı sorarsa izin verin; telefonun bağlanması için gereklidir.
3. Bilgisayarda **Özet → iPhone'da Kullan** bölümündeki **QR kodu** iPhone kamerasıyla okutun.
4. Telefonda açılan sayfada **Paylaş → Ana Ekrana Ekle** deyin ("Ev Ağım" simgesi oluşur).
5. **Modem** sekmesinde modem parolanızı bir kez girin.

> Program arka planda çalışır ve Windows açılınca kendiliğinden başlar (Ayarlar → **Windows ile başlat** ile kapatılır,
> Windows **Uygulamalar** listesinden kaldırılır). Yeni sürüm **Ayarlar → Güncelle** ile kurulur. Bilgisayar kapalıyken "Ev Ağım" simgesi açılmaz;
> hız testi için internet adresini kullanabilirsiniz.

### 3. Evin dışından erişim
1. Bilgisayarda **Özet → iPhone'da Kullan** ekranında **Her yerden erişim** anahtarını açın.
2. Yeni QR kodu iPhone ile okutun, açılan sayfayı Ana Ekrana ekleyin. Bu simge evde, dışarıda ve mobil veride çalışır.

- Bilgisayar açık olmalıdır. Prize takılıyken kendiliğinden uyuması önlenir (Ayarlar'dan kapatılabilir).
- Bağlantı Cloudflare hızlı tüneliyle kurulur (hesap gerekmez); `cloudflared` ilk açılışta Cloudflare'in GitHub sayfasından indirilir ve imzası denetlenir.
- Bilgisayar yeniden açıldığında adres değişir; telefonun yeni adrese ulaşması 20 dakikaya kadar sürebilir. Adres, imzalı olarak gizli bir ntfy.sh konusuna yazılır.
- QR kod evinizin anahtarıdır, paylaşmayın. Telefon kaybolursa bilgisayarda **Eşleşmeyi Sıfırla** deyin.

### 4. Yapay zekâ yorumu (isteğe bağlı)
**Ayarlar → API Anahtarı** bölümüne kendi Claude ya da Gemini anahtarınızı girin. Anahtar bilgisayarda şifreli saklanır.
Yapay zekâya yalnızca ölçüm sayıları ve plan gider; ağ adı, IP, MAC ve cihaz adları gitmez.

## Sık sorulanlar

**QR okutamıyorum.** Bilgisayardaki **Özet → iPhone'da Kullan** ekranında yazan adresi (ör. `http://192.168.1.20:8080`) Safari'ye yazın.
Modem işlemlerinde bir kez sorulan 6 haneli eşleştirme anahtarı da aynı ekranda yazar.

**"Ev Ağım" simgesi açılmıyor.** Bilgisayar açık mı? (Emin değilseniz masaüstündeki **Ağ Kontrol Merkezi** simgesine çift tıklayın.) Telefon evdeki Wi-Fi'da mı?
Bilgisayarın adresi değiştiyse QR'ı yeniden okutun.

**Modeme bağlanamıyor.** Kullanıcı adı EX20v'de çoğunlukla `user`'dır (Modem → Gelişmiş).
TP-Link ID ile değil, modem arayüzünün yerel parolasıyla giriş yapılır.
Modem arayüzü başka bir tarayıcıda açıksa önce oradan çıkış yapın (modem tek oturuma izin verir).

**Cihaz engelleme otomatik değil.** EX20v yazılımı bunu dışarıdan desteklemiyor; uygulama MAC adresini kopyalar ve
modemde izlenecek adımları gösterir.

**Kanal analizi çalışmıyor.** Bilgisayar Wi-Fi ile bağlı olmalı. Windows 11'de
**Ayarlar → Gizlilik ve güvenlik → Konum** altında "Konum hizmetleri" ve
"Masaüstü uygulamalarının konumunuza erişmesine izin ver" açık olmalı.

**Menü adları modemimde farklı.** Menü yolları `index.html` içindeki `MENU` nesnesindedir; yalnızca orayı düzeltin.

**Verilerim nerede?** Test geçmişi telefonda (veya eşleştirilmişse evdeki bilgisayarda) saklanır.
Modem parolası yalnızca evdeki bilgisayarda `agent/data/config.json` dosyasındadır. Hiçbir veri dışarı gönderilmez;
hız testi yalnızca Cloudflare'in ölçüm sunucusuyla veri alışverişi yapar.

## Geliştirme
```bash
pip install -r agent/requirements.txt
python agent/server.py                         # http://localhost:8080 , API belgesi: /api/docs
python -m unittest discover -s agent/tests     # netsh / arp / ping ayrıştırıcı testleri
```
- `index.html` tek dosyadır; derleme ve harici çerçeve yoktur (grafik ve QR kitaplıkları gerektiğinde CDN'den yüklenir).
- `main` dalına gelen her değişiklik GitHub Pages'e kendiliğinden yayınlanır (`.github/workflows/pages.yml`).
- Sürüm numarası dört yerde birlikte güncellenir: `VERSION`, `index.html`, `agent/server.py`, `sw.js`.
- Simgeler: [Lucide](https://lucide.dev) (ISC lisansı).

## Ağ Doktoru ve Tek Tuşla Optimize
Özet ekranındaki **Ağımı Optimize Et**, ölçüm sonuçlarına göre bir düzeltme planı çıkarır:
- **Otomatik uygulananlar:** modemin desteklediği güvenli ayarlar (ör. kapalı 5 GHz bandını açma). Tek onayla uygulanır.
- **Yönlendirmeli olanlar:** kanal, DNS ve QoS. Bunlar güvenlik gereği modemin kendi sayfasında yapılır; uygulama doğru değerleri hazırlar, kopyalar ve modem sayfasını açar. (TP-Link EX20v, bu ayarların dışarıdan değiştirilmesine izin vermez.)

## Modem parolasını bilmiyorsanız
**Modem → Şifremi Bilmiyorum — Otomatik Dene**, modeminizin markasına göre yaygın fabrika şifrelerini sırayla dener ve çalışanı gösterir. Varsayılan bir şifre hâlâ çalışıyorsa bu bir güvenlik riskidir; uygulama sizi uyarır ve değiştirmenizi önerir. Denenen şifreler herkese açık (modem etiketi/kılavuzu) bilgilerdir ve yalnızca kendi modeminize giriş içindir.

## Bilgisayar olmadan (yalnızca telefon)
Uygulamanın internet adresi tek başına şunları yapar: hız/gecikme/takılma testi, Ağ Doktoru ve sağlık puanı, DNS karşılaştırması, modem ayarları için hazır değerler ve markaya göre modem şifre yardımı. Modem ayarlarını, uygulamanın açtığı modem sayfasında (192.168.1.1) kendiniz yaparsınız.

Telefon tarayıcıları, bir internet sitesinin ev ağındaki modeme doğrudan erişmesine güvenlik gereği izin vermez. Bu yüzden **otomatik** işlemler — bağlı cihaz listesi, tek dokunuşla Wi-Fi aç/kapat, modemi yeniden başlatma, Wi-Fi kanal taraması — için evde çalışan yardımcı program (bilgisayar) gerekir. Bu adım isteğe bağlıdır; modeme kendiniz girip ayar yapmak için bilgisayara gerek yoktur.
