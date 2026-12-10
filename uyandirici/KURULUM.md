# Uyandırıcı: evdeki telefonla anında uyandırma (opsiyonel)

Nöbet modu en fazla 60 dk gecikmeyle uyandırır. Evde sürekli açık bir Android telefon olursa bu
program PC'yi **saniyeler içinde** Wake-on-LAN ile uyandırır, tamamen kapalı PC'yi de açabilir.
Nöbet moduyla birlikte çalışır.

Telefon evde, **Wi-Fi'a bağlı ve sürekli şarjda** kalmalı. Android 7 veya üstü gerekir.

## 1. İkinci bir Telegram botu

@BotFather → `/newbot` → ad: `Uyandırıcı`. PC botundan **ayrı** bir bot olmalı: Telegram aynı token'ı
iki cihazın aynı anda dinlemesine izin vermez.

## 2. PC'de Wake-on-LAN ayarı (yönetici PowerShell)

```powershell
.\scripts\wol_ayarla.ps1
```

Sihirli paketle uyanmayı açık tutar, desen eşleşmesiyle uyanmayı kapatır (gece rastgele uyanmasın)
ve telefona girilecek `PC_MAC` / `BROADCAST` değerlerini yazar.

Kapalı PC'yi de uyandırmak için ASUS BIOS'ta (açılışta `Del`):
`Advanced → APM Configuration → Power On By PCI-E = Enabled`, `ErP Ready = Disabled`.

## 3. Telefon

1. **F-Droid**'den (f-droid.org) **Termux** ve **Termux:Boot**'u kur. Play Store'daki Termux eski.
   Termux:Boot'u bir kez açıp kapat.
2. Bu klasördeki `uyandirici.env.example` dosyasını `uyandirici.env` olarak kopyalayıp doldur:
   - `BOT_TOKEN` = **Uyandırıcı** botunun token'ı
   - `ALLOWED_USER_IDS` = PC'deki `.env` dosyasındaki değerin aynısı
   - `PC_MAC`, `BROADCAST` = `wol_ayarla.ps1` çıktısındaki değerler
3. `uyandirici.py`, `uyandirici.env`, `termux_kur.sh` dosyalarını Telegram'da **Kayıtlı Mesajlar**'a
   gönderip telefonda indir.
4. Termux'ta:
   ```sh
   termux-setup-storage
   cd ~/storage/downloads/Telegram
   bash termux_kur.sh
   ```
5. Uyandırıcı botuna `/start` yaz, **📶 Uyandırıcı durumu**'na bas.

### Samsung pil ayarları (yoksa One UI Termux'u uyutur)

- **Ayarlar → Pil → Arka plan kullanım sınırları**: "Kullanılmayan uygulamaları uykuya al" **kapalı**;
  **Termux** ve **Termux:Boot**'u "Hiç uyumayan uygulamalar"a ekle.
- **Ayarlar → Uygulamalar → Termux → Pil** → **Kısıtlamasız**.
- **Pil → Diğer pil ayarları → Pili koru** → **açık** (sürekli şarjdaki pili korur).

## Sorun giderme

- Önce evde dene: PC'yi `/uyku` ile uyut, Termux'ta `python ~/uyandirici/uyandirici.py test`.
- PC Ethernet ile bağlı olmalı; Wi-Fi kartlarıyla WoL çoğu zaman çalışmaz.
- Modemde Wi-Fi "istemci izolasyonu" açıksa telefonun paketi PC'ye ulaşmaz.
- Günlük: `~/uyandirici/uyandirici.log`.
