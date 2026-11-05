#!/usr/bin/env bash
# Первичная настройка VPS (Ubuntu/Debian) для сайта DFM на bestune-sam.uz.
# Запуск на сервере:   sudo bash setup_server.sh  [email-для-letsencrypt]
#
# Что делает:
#   1. ставит nginx и certbot;
#   2. создаёт /var/www/dfm и конфиг nginx для домена;
#   3. получает бесплатный HTTPS-сертификат Let's Encrypt (certbot сам добавит SSL в конфиг
#      и настроит автопродление).
set -euo pipefail

DOMAIN="bestune-sam.uz"
WEBROOT="/var/www/dfm"
EMAIL="${1:-}"

if [[ $EUID -ne 0 ]]; then
  echo "Запусти через sudo: sudo bash $0 [email]"; exit 1
fi

echo "==> Проверяем DNS: $DOMAIN должен указывать на этот сервер"
SERVER_IP="$(curl -4 -s --connect-timeout 5 -m 8 https://api.ipify.org || true)"
DOMAIN_IP="$(timeout 8 getent ahostsv4 "$DOMAIN" | awk 'NR==1{print $1}' || true)"
echo "    IP сервера: ${SERVER_IP:-?}   IP домена: ${DOMAIN_IP:-не найден}"
if [[ -n "$SERVER_IP" && "$SERVER_IP" != "$DOMAIN_IP" ]]; then
  echo "!!  Домен пока не указывает на этот сервер. Создай A-запись $DOMAIN -> $SERVER_IP"
  echo "    и подожди обновления DNS, иначе certbot не выдаст сертификат."
  read -r -p "    Продолжить всё равно? [y/N] " ans
  [[ "$ans" =~ ^[Yy]$ ]] || exit 1
fi

echo "==> Ставим nginx и certbot"
apt-get update -y
apt-get install -y nginx certbot python3-certbot-nginx

echo "==> Папка сайта $WEBROOT"
mkdir -p "$WEBROOT"
if [[ ! -f "$WEBROOT/index.html" ]]; then
  echo '<!DOCTYPE html><meta charset="utf-8"><title>DFM</title><p>Сайт ещё не загружен — запусти deploy/upload.ps1 на компьютере.</p>' > "$WEBROOT/index.html"
fi
chown -R "${SUDO_USER:-root}":www-data "$WEBROOT"
chmod -R 755 "$WEBROOT"

echo "==> Конфиг nginx"
cat > /etc/nginx/sites-available/dfm <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;

    root $WEBROOT;
    index index.html;

    # Разрешаем странице доступ к USB (WebUSB)
    add_header Permissions-Policy "usb=(self)" always;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy no-referrer always;

    location / {
        try_files \$uri \$uri/ /index.html;
    }
    location ~* \.(js|css|map)\$ {
        add_header Cache-Control "public, max-age=3600";
        add_header Permissions-Policy "usb=(self)" always;
        add_header X-Content-Type-Options nosniff always;
    }
    location = /index.html {
        add_header Cache-Control "no-store";
        add_header Permissions-Policy "usb=(self)" always;
        add_header X-Content-Type-Options nosniff always;
    }
}
EOF
ln -sf /etc/nginx/sites-available/dfm /etc/nginx/sites-enabled/dfm
# Другие сайты на этом сервере (и default) НЕ трогаем: наш блок с server_name
# сам перехватит запросы к $DOMAIN.
if grep -rl "server_name[^;]*\b$DOMAIN\b" /etc/nginx/sites-enabled/ /etc/nginx/conf.d/ 2>/dev/null | grep -v "/dfm$"; then
  echo "!!  $DOMAIN уже упоминается в других конфигах выше — проверь, чтобы не было конфликта."
fi
if ! nginx -t; then
  echo "!!  Ошибка в конфиге nginx — откатываем наш сайт, остальные сайты не затронуты."
  rm -f /etc/nginx/sites-enabled/dfm
  exit 1
fi
systemctl enable --now nginx
systemctl reload nginx

if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  echo "==> Открываем порты 80/443 в ufw"
  ufw allow 'Nginx Full'
fi

echo "==> Получаем сертификат Let's Encrypt"
if [[ -n "$EMAIL" ]]; then
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect
else
  certbot --nginx -d "$DOMAIN" --redirect
fi

systemctl reload nginx
echo
echo "Готово: https://$DOMAIN"
echo "Автопродление сертификата: systemctl list-timers | grep certbot"
