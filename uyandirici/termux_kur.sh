#!/data/data/com.termux/files/usr/bin/bash
# Termux'ta Uyandırıcı'yı kurar ve telefon açılınca otomatik başlamasını sağlar.
# Kullanım: uyandirici.py, uyandirici.env ve bu dosya aynı klasördeyken:  bash termux_kur.sh
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DIR="$HOME/uyandirici"

for f in uyandirici.py uyandirici.env; do
  [ -f "$SRC/$f" ] || { echo "HATA: $SRC/$f bulunamadı."; exit 1; }
done

echo ">> Python kuruluyor..."
yes | pkg update >/dev/null 2>&1 || true
pkg install -y python >/dev/null

mkdir -p "$DIR"
if [ "$SRC" != "$DIR" ]; then
  cp "$SRC/uyandirici.py" "$SRC/uyandirici.env" "$DIR/"
fi
chmod 600 "$DIR/uyandirici.env"

echo ">> Bağlantı testi (WoL paketi gönderiliyor; PC açıksa etkisi yok)..."
(cd "$DIR" && python uyandirici.py test)

mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/uyandirici.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot tarafından telefon açılınca çalıştırılır.
termux-wake-lock
cd "$HOME/uyandirici"
while true; do
  python uyandirici.py >/dev/null 2>>hata.log
  sleep 10
done
EOF
chmod +x "$HOME/.termux/boot/uyandirici.sh"

if pgrep -f "python uyandirici.py" >/dev/null 2>&1; then
  echo ">> Uyandırıcı zaten çalışıyor."
else
  nohup "$HOME/.termux/boot/uyandirici.sh" >/dev/null 2>&1 &
  echo ">> Uyandırıcı başlatıldı."
fi
echo ""
echo "Kurulum tamam. Telegram'da Uyandırıcı botuna /durum yaz."
echo "Günlük: $DIR/uyandirici.log"
