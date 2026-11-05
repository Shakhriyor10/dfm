# DFM — выкладка на сервер (bestune-sam.uz)

## Быстрый старт для bestune-sam.uz

1. В DNS домена создай **A-запись** `bestune-sam.uz` → IP вашего VPS.
2. Скопируй скрипт настройки на VPS и запусти его (один раз):
   ```powershell
   scp deploy\setup_server.sh root@IP_VPS:/root/
   ssh root@IP_VPS "bash /root/setup_server.sh you@mail.com"
   ```
   Он поставит nginx, создаст конфиг и получит HTTPS-сертификат (certbot сам продлевает его).
3. Загрузи сайт (и потом после каждого изменения):
   ```powershell
   .\deploy\upload.ps1 -Server root@IP_VPS
   ```
4. Открой https://bestune-sam.uz

Агент `dfm_web.py` уже доверяет `https://bestune-sam.uz`, флаг `--allow-origin` для этого сайта не нужен.

### Вместо upload.ps1 — через git

Один раз на сервере (после `setup_server.sh`):

```bash
git clone https://github.com/Shakhriyor10/dfm.git /opt/dfm
rm -rf /var/www/dfm && ln -s /opt/dfm/web /var/www/dfm
```

Обновление сайта — коммит и push на компьютере, затем на сервере:

```bash
cd /opt/dfm && git pull
```

---


Сайт работает в двух режимах:

| Режим | Как работает | Что нужно пользователю |
|---|---|---|
| 🌐 **Браузер (WebUSB)** — основной | Браузер сам общается с телефоном по USB | Chrome / Edge / Opera на компьютере, кабель |
| 💻 **Агент** — запасной | Сайт подключается к программе `dfm_web.py` на компьютере пользователя | Python + папка DFM на компьютере |

Сайт сам выбирает режим: если браузер умеет WebUSB, используется он, если нет — предлагает агент.
Переключить режим можно вверху страницы.

## 1. Что выкладывать

Только папку **`web/`** — это обычные статические файлы:

```
web/
  index.html
  style.css
  app.js
  dist/webusb.js       ← собранный adb-движок для браузера
  dist/webusb.js.map
```

Python, adb.exe и APK на сервер класть **не нужно** — в режиме WebUSB файлы APK
выбираются на компьютере пользователя и никуда не загружаются.

## 2. HTTPS обязателен

WebUSB работает только на `https://` (или на `localhost`). Без сертификата сайт покажет
«Нужно защищённое соединение».

## 3. Вариант A — свой сервер (VPS) с nginx

```bash
# на сервере
sudo mkdir -p /var/www/dfm
# с компьютера (из папки C:\platform-tools)
scp -r web/* user@server:/var/www/dfm/
# на сервере: конфиг из deploy/nginx.conf (замените dfm.example.com на свой домен)
sudo cp nginx.conf /etc/nginx/sites-available/dfm
sudo ln -s /etc/nginx/sites-available/dfm /etc/nginx/sites-enabled/dfm
sudo certbot --nginx -d dfm.example.com
sudo nginx -t && sudo systemctl reload nginx
```

## 4. Вариант B — статический хостинг

Подойдёт любой хостинг статики с HTTPS (GitHub Pages, Netlify, Cloudflare Pages, Vercel):
просто загрузите содержимое папки `web/`.

## 5. Пересборка движка (если меняли `webusb/src`)

```bash
cd webusb
npm install
npm run build      # → web/dist/webusb.js
```

## 6. Режим «Агент» для сайта с сервера

Если у пользователя браузер без WebUSB, он запускает агент у себя на компьютере
и разрешает ему работать с вашим сайтом:

```bash
python dfm_web.py --allow-origin https://dfm.example.com
```

Сайт сам найдёт агента на `http://127.0.0.1:8765`. Без `--allow-origin` агент
не принимает команды от чужих сайтов — это защита, чтобы посторонний сайт не мог
ставить приложения на подключённый телефон.

## Частые проблемы

- **«USB занят программой adb»** — на компьютере запущен `adb.exe` (Android Studio,
  `dfm.py`, агент). Закройте его или выполните `adb kill-server`.
- **Телефон не виден в окне выбора** — включите «Отладку по USB», попробуйте другой кабель;
  на Windows может понадобиться USB-драйвер производителя (или Google USB Driver).
- **Метод 23 (системная установка)** — работает только если прошивка разрешает `adb root`.
