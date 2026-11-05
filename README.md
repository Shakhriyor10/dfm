# DFM — APK Installer

Установка APK на Android‑устройства через ADB — из консоли, с локального сайта
или прямо из браузера по USB (WebUSB). Сайт: **https://bestune-sam.uz**

## Состав

| Путь | Что это |
|---|---|
| `dfm.py` | Консольная версия: 28 методов установки, системная установка в `/system/priv-app`, диагностика |
| `dfm_web.py` | Локальный веб‑сервер (агент) — все методы `dfm.py` через сайт, только стандартная библиотека Python |
| `web/` | Сайт (статические файлы) — работает и через агент, и сам по себе через WebUSB |
| `webusb/` | Исходники WebUSB‑движка (порт логики `dfm.py` на JavaScript), собирается в `web/dist/webusb.js` |
| `deploy/` | Выкладка на VPS: `setup_server.sh` (nginx + certbot), `upload.ps1`, пример `nginx.conf` |
| `adb.exe`, `AdbWin*.dll` | ADB из Android platform-tools (лицензия — `NOTICE.txt`) |

## Запуск локально

```bash
python dfm_web.py          # откроется http://127.0.0.1:8765
python dfm.py              # консольная версия
```

## Сайт на сервере

Сайт — это папка `web/`. Обновление на сервере:

```bash
cd /opt/dfm && git pull
```

Подробно — в [deploy/README.md](deploy/README.md).

## Сборка WebUSB‑движка

```bash
cd webusb
npm install
npm run build
```
