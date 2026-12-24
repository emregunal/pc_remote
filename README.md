# PC Remote

Telegram'dan Windows bilgisayarı **uyut, uyandır, kilitle, kapat, yeniden başlat**, durumunu sor.
Uyandırma için ek cihaz gerekmez: **nöbet modu** var. **🎬 Video** bölümüyle oynayan videoyu
durdur/oynat, sesi aç/kıs/kapat, ekran görüntüsü al, "30 dk sonra uyu" de
(bkz. [Video ve ses](#video-ve-ses)).

## Nöbet modu nasıl çalışır?

Uyuyan bilgisayar Telegram'ı dinleyemez. Bu yüzden bilgisayar kendini belli aralıklarla kısa
süreliğine uyandırır (varsayılan **60 dk**).

```
 😴 /uyku ──► PC uyur ──(60 dk)──► kendi kendine uyanır (ekran kapalı, ~1 dk)
                 ▲                        │
                 │                        ├─ ☀️ Uyandır mesajı var mı?
                 │                        │     evet ─► AÇIK KALIR (/uyku ya da 1 saat kullanılmayınca uyur)
                 └────────── hayır ───────┘
```

- **☀️ Uyandır**'a istediğin an basabilirsin. Mesaj Telegram'da bekler ve PC en geç bir aralık
  içinde (60 dk) açılıp sana "☀️ Uyandım!" yazar.
- Açıldıktan sonra sen **😴 Uyku** diyene kadar ya da 60 dk kimse kullanmayana kadar açık kalır
  (bkz. [Otomatik uyku](#otomatik-uyku)).
- Kontrol sırasında bilgisayarın başında biri varsa (klavye/fare) tekrar uyutulmaz.
- PC hangi yolla uyursa uyusun (/uyku, güç düğmesi, Başlat menüsü, otomatik uyku, başka bir
  program) nöbet devam eder. Sıradaki zamanlayıcı PC uyanır uyanmaz kurulur. Böylece nöbet
  kontrolünün ortasında başka bir program PC'yi uyutsa bile bir aralık sonra yine uyanır.
- **Hazırda bekletme ve kapatmada nöbet yok.** Hazırda bekletmede her saat RAM'i diske yazmak
  SSD'yi gereksiz yorar; kapalı PC ise kendini uyandıramaz. Uzaktan geri açabilmek istiyorsan **Uyku** kullan.

Aralığı `.env` içinde `NOBET_ARALIK_DK` ile değiştirebilirsin (en az 5, kapatmak için 0).

**Sessiz saatler (varsayılan 21:00–09:00):** Bu saatlerde PC mesaja bakmak için uyanmaz. Gece
gönderilen ☀️ Uyandır 09:00'daki kontrolde işlenir. Sessiz saatler başlamadan önceki son kontrol
20:59'a çekilir. Saatleri `.env` içinde `NOBET_SESSIZ_SAATLER=21-9` ile değiştirebilirsin, `yok`
yazarsan her saat bakar.

**Gece kendiliğinden açılış:** PC sessiz saatlerde açılırsa (ör. Windows Update gece yeniden
başlattıysa) ve 15 dk boyunca kimse klavyeye/fareye dokunmazsa bot onu tekrar uyutur ve Telegram'a
"🌙 Gece kendiliğinden açıldım" yazar. Oturumu elle açtıysan ya da ☀️ Uyandır dediysen dokunmaz.
Kayıt defterinde Windows Update'in PC'yi uyandırması kapalı
(`HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU`, `AUPowerManagement=0`), ama bu
bilgisayarda (Windows 11 Home) yeniden başlatma için uyandırmayı engellemiyor: 10.12 sabahı 06:29'da
Windows Update PC'yi uyandırıp iki kez yeniden başlattı.

**Oturum açılmadan da çalışır:** Windows Update ya da elektrik kesintisi PC'yi yeniden başlatınca
kimse oturum açmaz. Bu yüzden iki görev var: `PC Remote (oturumsuz)` bilgisayar açılır açılmaz
başlar ve giriş ekranındayken de komutları karşılar. Sen oturum açınca işi birkaç saniye içinde
oturumdaki `PC Remote` görevine bırakır. Giriş ekranındayken 🔒 Kilitle'ye gerek yoktur (zaten
kilitli) ve klavye/fare takibi yapılamaz. Otomatik uyku ve gece açılışı kuralları aynen geçerli.

## Otomatik uyku

PC **60 dk** boyunca kullanılmazsa kendiliğinden uyur (nöbet devam eder). Şunlardan biri olursa
sayaç baştan başlar:

- klavyeye ya da fareye dokunulması,
- **☀️ Uyandır**: "1 saat daha açık kal" anlamına gelir,
- PC'nin uykudan dönmesi,
- başka bir programın PC'yi açık tutmak istemesi: video/film, sunum ya da oyun ekranı açık tutar,
  indirme, yedekleme ya da güncelleme de sistemi açık tutar.

Uyumadan **5 dk önce** Telegram'dan "⏳ … 5 dk sonra uykuya geçecek" mesajı gelir. Açık kalsın
istiyorsan ☀️ Uyandır'a bas. 📊 Durum ne kadar süre kaldığını gösterir.

Klavyeye dokunmadan uzaktan çalışan işler (ör. telefondan yönettiğin bir Claude oturumu) kullanım
sayılmaz. Böyle bir iş sürerken uyarı gelirse ☀️ Uyandır'a bas.

Süreyi `.env` içinde `OTOMATIK_UYKU_DK` ile değiştirebilirsin (en az 10, kapatmak için 0).
Windows'un kendi uyku süresi bu bilgisayarda "Asla" olarak duruyor. Otomatik uykuyu bot yapıyor,
çünkü ☀️ Uyandır sonrası PC'yi açık tutan da bot.

Modem üzerinden doğrudan (Wake-on-LAN + port yönlendirme) uyandırma bu hatta çalışmaz. Superonline
hattı CGNAT arkasında: modemin WAN IP'si `10.x` ile başlayan özel bir adres, yani dışarıdan gelen
bağlantı modeme ulaşmıyor.

---

## Kurulum

### 1. Telegram botu oluştur (telefondan 1 dk)

Telegram'da **@BotFather** → `/newbot` → ad: `PC Remote` → kullanıcı adı: `xxx_pc_bot` gibi benzersiz bir ad.
Verdiği **token**'ı (`123456789:AA...`) not al. Token şifre gibidir; `.env` git dışında tutulur.

### 2. Bilgisayar

PowerShell'de proje klasöründe:

```powershell
.\scripts\kur.ps1                                   # .venv + bağımlılıklar + .env
notepad .env                                        # BOT_TOKEN= satırına token'ı yapıştır
.\.venv\Scripts\python.exe -m pc_remote eslestir   # ekrandaki bağlantıyı telefonda aç → BAŞLAT
.\scripts\gorev_kur.ps1                             # açılışta ve oturum açılınca arka planda başlasın
```

`gorev_kur.ps1` bir kez yönetici onayı ister: açılışta, oturum açılmadan çalışan görev ancak
yönetici yetkisiyle kurulabiliyor. Parola saklanmaz (görev "S4U" türünde).

Eşleştirme, senin Telegram hesabını `.env` içindeki `ALLOWED_USER_IDS` satırına yazar. Bot başka
hiç kimsenin komutunu dinlemez, onlara cevap da vermez.

**Gerekli Windows ayarı:** Güç planında *"Uyandırma zamanlayıcılarına izin ver"* açık olmalı.
Bu bilgisayarda zaten açık. Kapalıysa bot açılışta Telegram'dan uyarır.

## Kullanım

| Buton / komut | Ne yapar |
|---|---|
| ☀️ Uyandır `/uyandir` | Uyuyorsa en geç 60 dk içinde açılır; açıksa 60 dk daha açık kalır (otomatik uyku sayacı baştan başlar) |
| 😴 Uyku `/uyku` | Uyutur (nöbet modu devrede). Biri PC'yi son 2 dk içinde kullandıysa önce sorar |
| 📊 Durum `/durum` | Açılış zamanı, CPU/RAM/disk, son klavye/fare hareketi, IP |
| 🔒 Kilitle `/kilitle` | Ekranı kilitler |
| 🛌 Hazırda Beklet `/hazirda` | RAM'i diske yazıp kapanır, **kendi kendine uyanmaz** |
| ⏻ Kapat `/kapat` | Onay ister, 30 sn sonra kapatır |
| 🔄 Yeniden Başlat `/yeniden` | Onay ister, 30 sn sonra yeniden başlatır |
| `/uyku 30` | 30 dk sonra uyutur (uyku zamanlayıcısı, `/uyku 1,5sa` da olur) |
| `/iptal` | Bekleyen kapatmayı/yeniden başlatmayı ya da uyku zamanlayıcısını durdurur |
| 🎬 Video `/video` | Video ve ses kumandası (aşağıda) |

Bot kendiliğinden de mesaj atar: **🟢 Bilgisayar açıldı**, **☀️ PC uyandı** (nöbet dışı uyanışlarda),
**⏳ / 😴 otomatik uyku** uyarısı.
Nöbet kontrolleri sessizdir, her saat mesaj gelmez.

## Video ve ses

**🎬 Video** butonu tek bir kumanda mesajı açar. Altındaki butona basınca işlem yapılır, mesaj
yeni durumla güncellenir ve telefonda üstte kısa bir sonuç yazısı belirir.

```
🎬 Video

▶️ House of the Dragon
Chrome · 6:30 / 1:13:44
🔊 Ses %45 · Headphones (High Definition Audio Device)

[▶️ Oynat]        [⏸ Durdur]
[⏪ 10 sn]         [⏩ 10 sn]
[⏮ Önceki]        [⏭ Sonraki]
[🔉 Sesi kıs]      [🔊 Sesi aç]
[🔇 Sesi kapat]    [📸 Ekran görüntüsü]
[⏲️ Uyku zamanlayıcı] [🔄 Yenile]
```

| Komut | Ne yapar |
|---|---|
| `/oynat` `/durdur` | Videoyu/müziği oynatır, durdurur. Durdur, oynayan her şeyi durdurur |
| `/onceki` `/sonraki` | Önceki/sonraki video ya da şarkı |
| `/geri` `/ileri` | 10 sn sarar; `/ileri 60` 1 dk sarar |
| `/ses` | Ses düzeyini gösterir. `/ses 40` %40 yapar, `/ses +` / `/ses -` 10 açar/kısar |
| `/sessiz` | Sesi kapatır, tekrar gönderince geri açar |
| `/ekran` | Her ekranın görüntüsünü ayrı fotoğraf olarak gönderir |
| `/uyku 30` | 30 dk sonra uyutur. Panelde ⏲️ ile 15 dk–2 sa arası seçilir |

- Oynat/durdur, Windows'un **medya oturumları** üzerinden çalışır: tarayıcı (YouTube, Netflix,
  HBO), Spotify, Filmler ve TV gibi uygulamalar "şu an ne çalıyor" bilgisini Windows'a bildirir
  (klavyedeki ses tuşuna basınca çıkan küçük kutu). Bu yüzden ekran kilitliyken de çalışır ve
  panelde neyin oynadığı görünür. Kendini bildirmeyen eski programlarda klavyedeki oynat/durdur
  tuşuna basılmış gibi yapılır.
- İleri/geri sarmayı her site desteklemez; desteklemeyende "desteklemiyor" yazar.
- **Sesi aç**, ses kapalıysa önce sesi geri açar, düzeyi değiştirmez.
- **Uyumadan önce oynayan video durdurulur** (😴 Uyku, otomatik uyku, zamanlayıcı, hazırda
  bekletme). Yoksa PC her uyandığında, saatlik nöbet kontrolünde bile, video kaldığı yerden sesli
  devam ederdi.
- **Uyku zamanlayıcısı** dolduğunda biri klavye/fareyi son 2 dk içinde kullandıysa uyutmaz, haber
  verir. PC zamanlayıcı dolmadan başka bir yolla uyursa zamanlayıcı iptal olur.
- **Ekran görüntüsü:** Netflix, HBO gibi korumalı videolar ekran görüntüsünde siyah çıkar (Windows
  bunu engeller); bot bunu mesajda belirtir. Ekran kilitliyken görüntü alınamaz.
- PC uyurken basılan video butonları uyanınca uygulanmaz ("PC uyurken basılmış" der). Uyurken
  gönderilen `/oynat` gibi komutlar da 2 dakikadan eskiyse uygulanmaz.
- Oturum açık değilken (giriş ekranında) video ve ses kontrolü çalışmaz.

## Güvenlik ve güvenilirlik

- Yalnızca eşleştirilmiş Telegram hesabı ve yalnızca özel sohbet kabul edilir.
- Eski uyku/kapat komutları uygulanmaz. Örneğin PC kapalıyken gönderilip birikmiş bir `/uyku`,
  PC açılınca bilgisayarı tekrar uyutmaz (`MAX_COMMAND_AGE`, varsayılan 120 sn).
  `/uyandir` ise bilerek bu sınırın dışında, çünkü nöbet modunda saatlerce bekleyebilir.
- Uyumadan önce komut Telegram'a "işlendi" olarak bildirilir. Yoksa PC uyanınca aynı `/uyku`
  tekrar gelir ve bilgisayar hemen yeniden uyurdu.
- Onay butonları 2 dakika sonra geçersiz olur ve yalnızca bir kez çalışır.
- Uyku için `rundll32 powrprof.dll,SetSuspendState` kullanılmaz. Hazırda bekletme açık olduğundan o
  yöntem PC'yi uyku yerine hazırda bekletmeye geçirirdi. Bunun yerine Windows API'si doğrudan çağrılır.

## Sınırlamalar

- Kapat/yeniden başlat sonrası bot, oturum açılmasını beklemeden açılışta başlar (oturumsuz görev).
  Windows'un "güncellemeden sonra oturum açma bilgilerimi kullan" özelliğine güvenilmiyor: 10.12'deki
  güncelleme yeniden başlatmasından sonra oturumu açmadı (hesap yalnızca Windows Hello ile açılıyor,
  muhtemel sebep bu).
- Nöbet uyanışında fanlar ~1 dk döner, ekran açılmaz.

## Sorun giderme

- Günlük: `logs\pc_remote.log` (nöbet kontrolleri de buraya yazılır).
- **Bot cevap vermiyorsa ya da kodu değiştirdiysen:** masaüstündeki **PC Remote'u yeniden başlat**
  kısayoluna çift tıkla. Botu durdurup yeniden başlatır, hazır olunca pencere kendiliğinden kapanır
  ve Telegram'a "🟢 PC Remote başladı" gelir. Yönetici onayı istemez. Başlayamazsa sebebini ve
  günlüğün son satırlarını gösterir. Kısayol yoksa: `.\scripts\yeniden_baslat.ps1 -KisayolKur`
  (kısayolsuz çalıştırmak için `.\scripts\yeniden_baslat.ps1`).
- Botu durdurmak/kaldırmak: `.\scripts\gorev_kaldir.ps1` (iki görevi de kaldırır, yönetici onayı ister)
- Uzaktan komutlar cevapsız kalıyorsa günlükte o saatte `PC Remote çalışıyor` satırı var mı bak.
  Oturumsuz kopya `(oturum açık değil)` diye yazar, oturum açılınca "devrediliyor" yazıp kapanır.
- `409` hatası: aynı token ile iki kopya çalışıyor (ör. görev çalışırken elle de başlattın).
- Nöbet uyanmıyor: `.env` içinde `NOBET_ARALIK_DK` 0 olmamalı, güç planında uyandırma
  zamanlayıcıları açık olmalı, PC hazırda bekletmede değil uykuda olmalı.

## İleride: anında uyandırma (opsiyonel)

Evde sürekli açık bir Android telefon olursa, `uyandirici/` klasöründeki program Wake-on-LAN ile
**anında** uyandırır, kapalı PC'yi de açabilir. Nöbet moduyla birlikte çalışır. Kurulumu:
[uyandirici/KURULUM.md](uyandirici/KURULUM.md).

## Geliştirme

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```
