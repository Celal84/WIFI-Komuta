# Plan: modem bağlantısını kolaylaştırma (v1.7.0)

Durum: **Aşama 1 kodlandı (v1.7.0)**; kullanıcının parolayı bir kez girmesi ve `tani.json` bekleniyor. Hazırlanma: 30.12.2026.

## İstek
Kullanıcı modem kullanıcı adı ve parolasının uygulamaya gömülmesini, bağlantının sorunsuz olmasını istiyor. "Bu iş olmazsa uygulama pratikliğini yitirecek."

## Karar: parola koda gömülmez
Depo herkese açık, kurulum dosyası GitHub'da. Parola koda, pakete, günlüğe ya da sohbete yazılmaz.
Aynı kolaylık: parola bilgisayardaki programa **bir kez** girilir, Windows hesabına bağlı şifreli saklanır (DPAPI, zaten var), güncellemede korunur, telefonda bir daha sorulmaz.

## Modemde parolasız ölçülenler (192.168.1.1, EX20v)
- Giriş: `cgi/getParm` (1024 bit RSA, PKCS#1 v1.5) + `POST /cgi/login?UserName=..&Passwd=..`. Kütüphanedeki `TPLinkMR200Client` aynı yöntemi kullanıyor.
- `cgi/getGDPRParm` 500 veriyor; EX istemcileri bu modeme uymuyor.
- Giriş sayfası kuralı: `authTimes >= 5` olunca 600 sn kilit, kalan süre `600 - forbidTime`.
- `cgi/getBusy` şu an `isLogined=1`: modeme başka bir oturum açık. Modem tek oturum kabul ediyor.
- Ad ve parola en çok 15 karakter.

## Bilinmeyenler
- Doğru parolayla giriş bu modemde hiç başarılı olmadı/doğrulanmadı.
- Giriş reddinin nedeni (yanlış ad/parola, açık oturum, kütüphane uyumsuzluğu) bilinmiyor: kütüphane modemin giriş yanıtını okumuyor.
- Giriş olsa bile `MR200` veri sorguları (cihaz, Wi-Fi) bu modemin veri modeline uymayabilir (EX serisi TR-181 `DEV2_*` nesneleri kullanır).

## Bulunan mevcut hatalar (v1.6.1)
1. "Varsayılan şifreleri dene" 14 denemeye kadar gidiyor; modem 5'te kilitliyor.
2. `router.refusal` kilidi `forbidTime > 0` ile anlıyor; doğrusu `authTimes >= 5`.
3. `detect` sonrası açık oturum ve kilit durumu giriş öncesi denetlenmiyor.

## Opus denetimi (30.12.2026): 2 kritik, plana işlendi
- K1: Nöbetçi kayıtlı parolayla 5 dk'da bir modeme giriyor; ret sürerse modem kilitlenir. İlk redde kalıcı "giriş durduruldu" bayrağı (yalnız yeni parola ya da elle "yeniden dene" kaldırır); `isLogined=1` iken otomatik giriş yok; `authTimes>=3` iken deneme yok.
- K2: Kütüphanenin belirteç deseni açgözlü (`var token="(.*)";`), doğru parola başarısız görünebilir. Desen `"([^"]+)"`, giriş yanıtındaki `$.ret` okunur, ardından `/cgi/info`; giriş, belirteç ve veri ayrı sonuçlanır; parola **giriş** başarılıysa kaydedilir.
- Veri: `LAN_*/WAN_*` ve `DEV2_*` nesne aileleri ile iki istek biçimi salt okunur sınanır; yazmada `ret` denetlenir, değer geri okunur.
- EX20v tanınınca başka istemci ya da Provider denenmez; "varsayılanları dene" sunucuda da kapanır.
- Rapor ve hatalar izinli alan listesiyle; ham istisna, URL, gövde yazılmaz (şifreli parola da sırdır). Her istekte süre sınırı, hata olsa da çıkış.
- Form: kullanıcı adı görünür, 15 karakter uyarısı; parola kaydı yalnız bu bilgisayardan (loopback).
- Sıra: bu düzeltmeler + sahte modem testleri → modem oturumu kapalıyken tek gerçek deneme → veri istemcisi → form.

## Fable denetimi (30.12.2026): 1 yeni kritik, plana işlendi (yukarıdaki maddelerle çelişirse bu bölüm geçerli)
- K3: "`isLogined=1` ise otomatik giriş yok" kuralı bayat bir oturumda uygulamayı hiç bağlamaz. Her çıkıştan sonra `getBusy` ile doğrulanır; program kendi bayat oturumunu devralır; yabancı oturumda arka plan bekler, kullanıcı tek onayla (kalıcı ayar) devralır. Tanı, oturumun ne kadar sürede düştüğünü ölçer.
- Bütün giriş yolları (nöbetçi, `/api/router/status`, `/api/devices`, form, tanı) tek kapıdan geçer.
- "Giriş durduruldu" bayrağı yalnız denemeden sonra `authTimes` artarsa konur; zaman aşımı, 5xx, meşgul durumunda artan aralıkla beklenir.
- Parola hiçbir yanıtta dönmez (`try-defaults`); ham istisna arayüze verilmez (`router_call`).
- Çözülemeyen DPAPI kaydı silinmez, dosyada korunur.
- Aşama 2 ve 3, tanı raporu görülmeden yazılmaz.

## Aşamalar
### 1. Tanı (v1.7.0-ön) — önce bu
- Modem ekranında **Bağlantıyı Sına**: erişim, giriş yöntemi, hatalı deneme sayısı, açık oturum, giriş yanıt kodu, okunabilen veri nesneleri. Rapor kopyalanabilir; parola, belirteç, çerez, MAC ve WAN IP içermez.
- Tek giriş denemesi. Açık oturum varsa önce sorar, kilitliyse hiç denemez ve geri sayım gösterir.
- Kullanıcı parolayı bilgisayardaki pencereye yazar; rapor okunur.
- Çıkış ölçütü: girişin neden reddedildiği ya da hangi nesnelerin okunduğu belli.

### 2. Modeme özel istemci
- `agent/ex20v.py`: giriş (yanıt kodu okunur, oturum belirteci alınır) + tanıda çalışan nesnelerle durum, cihaz listesi, Wi-Fi aç/kapat, yeniden başlat.
- Her işlem sonunda çıkış yapılır. Durum yanıtı kısa süre önbelleğe alınır (gereksiz giriş yok).
- Desteklenmeyen işlem düğmesi gösterilmez.

### 3. Kolaylık
- Tek form: kullanıcı adı (admin/user seçimi ya da elle), parola (göster düğmesi, 15 karakter), **Kaydet ve Bağlan**.
- Kayıt yalnız giriş başarılıysa yapılır. Sonra açılışta kendiliğinden bağlanır.
- "Varsayılan şifreleri dene" bu modemde kaldırılır.
- Hatalar tek cümle + yapılacak iş (yanlış parola / kilit süresi / başka oturum / modeme ulaşılamıyor).
- Parola yalnız bilgisayardan kaydedilir; telefonda hiç sorulmaz.

### 4. Yedek yol (modem yine vermezse)
Cihaz listesi, ölçüm, kesinti kaydı, hızlandırma planı modem girişi olmadan çalışmaya devam eder. Modem sekmesi "modem sayfasını aç + yapılacak ayar" rehberine döner; giriş zorunlu görünmez.

## Doğrulama
Birim testleri (sahte modem yanıtlarıyla), gerçek modemde tek denemeli giriş, telefondan cihaz listesi, güncellemeden sonra kaydın korunması.

## Kullanıcıya sorular
1. Modem sayfasına (192.168.1.1) tarayıcıdan hangi kullanıcı adıyla girebiliyor?
2. Modem sayfası açıkken programın o oturumu kapatıp bağlanması sorun olur mu?

## v1.8.0: teşhis, otomatik onarım ve yeni araçlar (31.12.2026)
- Yapıldı: Sorun Nerede? / Otomatik Onar (`agent/doktor.py`), yapay zekâ doktoru, kesintide onarım; bufferbloat notu, kanal çakışma haritası, yerel servisler, cihaz günlüğü, ağdan uyandırma, saatli hız kaydı ve sağlayıcı raporu, Telegram/webhook (`agent/araclar.py`).
- Denenmedi: gerçek onarım işlemleri (Wi-Fi yeniden bağlama, IP yenileme, yönetici işlemleri), gerçek Telegram hesabı, gerçek yapay zekâ isteği, ağdan uyandırma, iPhone.
- Yok: mDNS keşfi (yalnız kapı yoklaması). Modem içi komutlar hâlâ tek seferlik parola kaydını bekliyor (tani.json yok).

## v1.8.1 (31.12.2026)
- Gerçek modemde giriş kabul edildi, belirteç sayfadan okunamadı. Sayfa isteği tarayıcıya benzetildi, yeniden deneme ve güvenli iz (`giris_izi.json`, değer yok) eklendi. Gerçek modemde doğrulanmadı; kullanıcının yeni denemesi bekleniyor.

## v1.8.3 (31.12.2026)
- Kök neden: TR EX20v girişten sonra belirteç (TokenID) vermiyor, ana sayfayı yalnız JSESSIONID çereziyle açıyor. Belirteç artık zorunlu değil; çıkış kendi isteğiyle yapılıyor. Sayfa kaydı kaldırıldı.

## v1.9.0 (31.12.2026): Aşama 2, modem verisi
- Giriş gerçek modemde çalıştı (tani.json: LAN_HOST_ENTRY, LAN_WLAN, IGD_DEV_INFO var; DEV2_* yok). `agent/modemveri.py`: cihazlar, yayınlar, sürüm, WAN, DSL; Wi-Fi aç/kapat, yeniden başlatma. Wi-Fi parolası hiç istenmez.

## v1.10.0 (31.12.2026)
- `agent/kesif.py`: mDNS, SSDP, NetBIOS, açık kapı ve web başlığından cihaz adı/marka/model/tür.
- Onarım: güvenli adımlar, sorun sürerse yapay zekâ seçimi; modem yeniden başlatma ayrı izinli.
- Arayüz sadeleşti: Araçlar sayfası, katlanan ayrıntılar.
