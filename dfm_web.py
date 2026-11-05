"""DFM Web — веб-интерфейс для dfm.py.

Запуск:  python dfm_web.py   (откроется http://127.0.0.1:8765)
Все действия dfm.py (установка APK всеми методами, диагностика, отчеты)
выполняются с сайта. Только стандартная библиотека Python, без pip.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import dfm

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

ADB = dfm.ADB
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Сколько шагов (строк "Пробуем: ...") примерно делает автоматический режим —
# нужно только для полосы прогресса.
AUTO_MODE_STEPS = 6 + 4 + 5 + 7 + 1


# --------------------------------------------------------------------------- #
#  Запуск adb для веб-части (опрос устройств, скриншоты)
# --------------------------------------------------------------------------- #

def adb_raw(args, serial=None, timeout=15, binary=False):
    cmd = [ADB] + (["-s", serial] if serial else []) + args
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if binary:
        return r.stdout if r.returncode == 0 else None
    return r.stdout.decode("utf-8", "ignore").strip()


def getprops(serial):
    out = adb_raw(["shell", "getprop"], serial=serial) or ""
    props = {}
    for m in re.finditer(r"\[([^\]]+)\]: \[([^\]]*)\]", out):
        props[m.group(1)] = m.group(2)
    return props


def battery_info(serial):
    out = adb_raw(["shell", "dumpsys", "battery"], serial=serial) or ""
    level = re.search(r"level:\s*(\d+)", out)
    status = re.search(r"status:\s*(\d+)", out)
    return {
        "level": int(level.group(1)) if level else None,
        "charging": bool(status and status.group(1) in {"2", "5"}),
    }


def storage_info(serial):
    out = adb_raw(["shell", "df", "-k", "/data"], serial=serial) or ""
    lines = [l for l in out.splitlines() if l.strip()]
    if len(lines) >= 2:
        parts = lines[-1].split()
        try:
            total, used = int(parts[1]), int(parts[2])
            return {"total": total * 1024, "used": used * 1024}
        except (ValueError, IndexError):
            pass
    return None


_DETAIL_CACHE = {}


def list_devices():
    out = adb_raw(["devices", "-l"], timeout=8)
    if out is None:
        return {"adb": False, "devices": []}
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        extra = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        dev = {
            "serial": serial,
            "state": state,
            "model": extra.get("model", "").replace("_", " "),
            "device": extra.get("device", ""),
            "transport": "wifi" if ":" in serial else "usb",
        }
        if state == "device":
            cached = _DETAIL_CACHE.get(serial)
            if not cached or time.time() - cached["ts"] > 20:
                props = getprops(serial)
                cached = {
                    "ts": time.time(),
                    "manufacturer": props.get("ro.product.manufacturer", ""),
                    "model": props.get("ro.product.model", dev["model"]),
                    "android": props.get("ro.build.version.release", ""),
                    "sdk": props.get("ro.build.version.sdk", ""),
                    "abi": props.get("ro.product.cpu.abi", ""),
                    "brand": props.get("ro.product.brand", ""),
                    "battery": battery_info(serial),
                    "storage": storage_info(serial),
                }
                _DETAIL_CACHE[serial] = cached
            dev.update({k: v for k, v in cached.items() if k != "ts"})
        devices.append(dev)
    return {"adb": True, "devices": devices}


# --------------------------------------------------------------------------- #
#  Информация об APK (иконка + размер)
# --------------------------------------------------------------------------- #

def apk_icon(apk_path):
    """Пытается найти иконку лаунчера внутри APK (эвристика)."""
    try:
        with zipfile.ZipFile(apk_path) as z:
            pngs = [
                i for i in z.infolist()
                if i.filename.lower().endswith((".png", ".webp"))
                and i.filename.startswith("res/")
            ]
            preferred = [
                i for i in pngs
                if re.search(r"ic_launcher(?!_background|_foreground)", i.filename)
                and "round" not in i.filename
            ] or [i for i in pngs if "ic_launcher" in i.filename] or [
                i for i in pngs if "mipmap" in i.filename
            ]
            if not preferred:
                return None, None
            best = max(preferred, key=lambda i: i.file_size)
            mime = "image/webp" if best.filename.endswith(".webp") else "image/png"
            return z.read(best), mime
    except (zipfile.BadZipFile, OSError):
        return None, None


def apk_catalog():
    items = []
    for folder, source in ((BASE_DIR, "local"), (UPLOAD_DIR, "upload")):
        for p in sorted(folder.glob("*.apk")):
            st = p.stat()
            items.append({
                "id": f"{source}:{p.name}",
                "name": p.name,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "source": source,
            })
    return items


def resolve_apk(apk_id):
    if not apk_id or ":" not in apk_id:
        return None
    source, name = apk_id.split(":", 1)
    folder = {"local": BASE_DIR, "upload": UPLOAD_DIR}.get(source)
    if not folder or "/" in name or "\\" in name or ".." in name:
        return None
    p = folder / name
    return p if p.is_file() and p.suffix.lower() == ".apk" else None


# --------------------------------------------------------------------------- #
#  Задачи: выполняем функции dfm.py в потоке и стримим вывод в браузер
# --------------------------------------------------------------------------- #

class Job:
    def __init__(self, kind, title, total_steps=0):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.title = title
        self.events = []
        self.cond = threading.Condition()
        self.status = "running"
        self.total_steps = total_steps
        self.steps = 0
        self.started = time.time()
        self.ended = False  # True только после события "end"

    def emit(self, type_, **data):
        with self.cond:
            self.events.append({"type": type_, "t": time.time() - self.started, **data})
            if type_ == "end":
                self.ended = True
            self.cond.notify_all()


JOBS = {}
JOB_LOCK = threading.Lock()  # одна операция с adb за раз
CURRENT = {"job": None}


class JobIO:
    """Подменяет print/input внутри модуля dfm на время задачи."""

    def __init__(self, job, options):
        self.job = job
        self.options = options or {}

    def print(self, *args, sep=" ", end="\n", **_):
        text = sep.join(str(a) for a in args)
        for line in text.split("\n"):
            stripped = line.strip()
            if not stripped:
                continue
            if set(stripped) == {"="}:
                continue
            if stripped.startswith("Пробуем:"):
                self.job.steps += 1
                self.job.emit(
                    "step",
                    title=stripped.split(":", 1)[1].strip(),
                    n=self.job.steps,
                    total=self.job.total_steps,
                )
            elif stripped.startswith("Exit code:"):
                code = stripped.split(":", 1)[1].strip()
                self.job.emit("exit", code=code)
            else:
                self.job.emit("log", text=line.rstrip())

    def ask_yes_no(self, question):
        """Вопросы dfm.py отвечаются флажками с сайта."""
        q = question.lower()
        if q.startswith("удалить"):
            answer = True
        elif "перезагруз" in q:
            answer = bool(self.options.get("reboot"))
        elif "системн" in q:
            answer = bool(self.options.get("system"))
        elif "пользовател" in q:
            answer = bool(self.options.get("newUser"))
        else:
            answer = False
        self.job.emit("log", text=f"? {question} -> {'да' if answer else 'нет'} (настройка на сайте)")
        return answer


_ORIG_ASK = dfm.ask_yes_no
_ORIG_HEADER = dfm.print_header


def make_print_header(job):
    def print_header(title):
        job.emit("header", title=title)
        for line in ("", "=" * 60, title, "=" * 60):
            dfm.log_line(line)

    return print_header


def run_job(job, serial, func, options=None):
    def target():
        with JOB_LOCK:
            CURRENT["job"] = job
            io_ = JobIO(job, options)
            old_serial = os.environ.get("ANDROID_SERIAL")
            dfm.REPORT_LINES.clear()
            dfm.print = io_.print
            dfm.ask_yes_no = io_.ask_yes_no
            dfm.print_header = make_print_header(job)
            if serial:
                os.environ["ANDROID_SERIAL"] = serial
            ok = False
            try:
                job.emit("start", title=job.title, serial=serial)
                ok = bool(func())
                job.status = "success" if ok else "done"
            except Exception as exc:  # noqa: BLE001
                job.status = "error"
                job.emit("log", text=f"Ошибка: {exc}")
                job.emit("log", text=traceback.format_exc())
            finally:
                try:
                    dfm.save_report()
                except OSError:
                    pass
                dfm.print_header = _ORIG_HEADER
                del dfm.print
                dfm.ask_yes_no = _ORIG_ASK
                if old_serial is None:
                    os.environ.pop("ANDROID_SERIAL", None)
                else:
                    os.environ["ANDROID_SERIAL"] = old_serial
                job.emit("end", status=job.status, ok=ok)
                CURRENT["job"] = None

    threading.Thread(target=target, daemon=True).start()


TOOLS = {
    "diagnose": ("Проверка устройства", lambda: (dfm.diagnose_device(), True)[1]),
    "system": ("Топ-диагностика системы", lambda: (dfm.run_system_diagnostics(), True)[1]),
    "installers": ("Включить установщики и файловые менеджеры", lambda: (dfm.enable_system_installers(), True)[1]),
    "unknown": ("Открыть настройки неизвестных источников", dfm.open_unknown_sources_settings),
}


def start_install(apk_path, method, serial, options):
    title_map = dict(dfm.INSTALL_MENU)
    if method == "0":
        title = "Авто: все методы по очереди"
        total = AUTO_MODE_STEPS
        func = lambda: dfm.install_methods(str(apk_path))  # noqa: E731
    else:
        title = title_map.get(method, method)
        total = 1
        func = lambda: dfm.install_with_selected_method(str(apk_path), method)  # noqa: E731

    def full():
        installed = func()
        if installed and method not in {"28", "29"}:
            dfm.grant_post_install_permissions(str(apk_path))
        return installed

    job = Job("install", f"{apk_path.name} — {title}", total_steps=total)
    job.apk = apk_path.name
    JOBS[job.id] = job
    run_job(job, serial, full, options=options)
    return job


# --------------------------------------------------------------------------- #
#  HTTP
# --------------------------------------------------------------------------- #

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".map": "application/json; charset=utf-8",
}

# Сайты (с сервера), которым агент разрешает управлять телефоном через себя.
# Добавляются флагом --allow-origin https://site или переменной DFM_ALLOW_ORIGINS
# (через запятую). Никогда не ставьте сюда "*": любой сайт смог бы ставить APK.
DEFAULT_ALLOWED_ORIGINS = {"https://bestune-sam.uz"}  # наш сайт на VPS

ALLOWED_ORIGINS = DEFAULT_ALLOWED_ORIGINS | {
    o.strip().rstrip("/")
    for o in os.environ.get("DFM_ALLOW_ORIGINS", "").split(",")
    if o.strip()
}

SAFE_NAME = re.compile(r"[^A-Za-z0-9А-Яа-яЁё._ ()\-]+")


class Handler(BaseHTTPRequestHandler):
    server_version = "DFMWeb/1.0"

    def log_message(self, fmt, *args):  # тише в консоли
        if "/api/devices" in (args[0] if args else ""):
            return
        sys.stderr.write("  " + (fmt % args) + "\n")

    # ---- CORS для сайта с сервера ----
    def origin_allowed(self):
        origin = (self.headers.get("Origin") or "").rstrip("/")
        return bool(origin) and origin in ALLOWED_ORIGINS

    def end_headers(self):
        if self.origin_allowed():
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Private-Network", "true")
        super().end_headers()

    def do_OPTIONS(self):
        if not self.origin_allowed():
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-File-Name")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- helpers ----
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, body, mime, cache=False):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def same_origin(self):
        """Защита от запросов с чужих сайтов (CSRF) к локальному серверу."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        return urlparse(origin).netloc == host or self.origin_allowed()

    # ---- GET ----
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        qs = parse_qs(url.query)

        if path.startswith("/api/") and not self.same_origin():
            return self.send_json({"error": "forbidden"}, 403)

        if path == "/api/devices":
            return self.send_json(list_devices())
        if path == "/api/apks":
            return self.send_json({"apks": apk_catalog()})
        if path == "/api/methods":
            return self.send_json({
                "methods": [{"id": "0", "title": "Автоматически: все методы по очереди"}]
                + [{"id": n, "title": t} for n, t in dfm.INSTALL_MENU if n not in {"25", "26", "27", "29"}],
                "tools": [{"id": k, "title": v[0]} for k, v in TOOLS.items()],
            })
        if path == "/api/status":
            job = CURRENT["job"]
            return self.send_json({"busy": job is not None, "job": job and job.id})
        if path == "/api/system-apps":
            return self.send_json({"apps": list(dfm.load_system_apps().values())})
        if path == "/api/report":
            text = dfm.REPORT_FILE.read_text("utf-8") if dfm.REPORT_FILE.exists() else ""
            return self.send_json({"text": text})
        if path == "/api/icon":
            apk = resolve_apk(qs.get("id", [""])[0])
            data, mime = apk_icon(apk) if apk else (None, None)
            if not data:
                self.send_response(204)
                self.end_headers()
                return
            return self.send_bytes(data, mime, cache=True)
        if path == "/api/screen":
            serial = qs.get("serial", [None])[0]
            png = adb_raw(["exec-out", "screencap", "-p"], serial=serial, timeout=10, binary=True)
            if not png or not png.startswith(b"\x89PNG"):
                self.send_response(204)
                self.end_headers()
                return
            return self.send_bytes(png, "image/png")
        if path.startswith("/api/jobs/") and path.endswith("/events"):
            return self.stream_job(path.split("/")[3])

        # статика
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in file.parents or not file.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_bytes(file.read_bytes(), MIME.get(file.suffix, "application/octet-stream"))

    def stream_job(self, job_id):
        job = JOBS.get(job_id)
        if not job:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        idx = 0
        try:
            while True:
                with job.cond:
                    while idx >= len(job.events) and not job.ended:
                        job.cond.wait(timeout=15)
                        if idx >= len(job.events):
                            break
                    batch = job.events[idx:]
                    idx += len(batch)
                    finished = job.ended and idx >= len(job.events)
                if not batch:
                    self.wfile.write(b": ping\n\n")
                for ev in batch:
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
                if finished:
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---- POST ----
    def do_POST(self):
        if not self.same_origin():
            return self.send_json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path

        if path == "/api/upload":
            return self.handle_upload()

        if CURRENT["job"] is not None and path in ("/api/install", "/api/tool", "/api/system-remove"):
            return self.send_json({"error": "Уже выполняется другая операция"}, 409)

        if path == "/api/install":
            data = self.read_json()
            apk = resolve_apk(data.get("apk"))
            method = str(data.get("method", "0"))
            valid = {"0", *[n for n, _ in dfm.INSTALL_MENU]}
            if not apk:
                return self.send_json({"error": "APK не найден"}, 400)
            if method not in valid:
                return self.send_json({"error": "Неизвестный метод"}, 400)
            job = start_install(apk, method, data.get("serial"), {
                "newUser": bool(data.get("allowNewUser")),
                "system": bool(data.get("allowSystem")),
                "reboot": bool(data.get("reboot")),
            })
            return self.send_json({"job": job.id})

        if path == "/api/tool":
            data = self.read_json()
            tool = TOOLS.get(data.get("tool"))
            if not tool:
                return self.send_json({"error": "Неизвестный инструмент"}, 400)
            job = Job("tool", tool[0])
            JOBS[job.id] = job
            run_job(job, data.get("serial"), tool[1])
            return self.send_json({"job": job.id})

        if path == "/api/system-remove":
            data = self.read_json()
            folder = str(data.get("folder", "")).strip()
            if not dfm.SAFE_FOLDER.match(folder):
                return self.send_json({"error": "Недопустимое имя папки"}, 400)
            package = data.get("package") or None
            job = Job("tool", f"Удаление {dfm.PRIV_APP_DIR}/{folder}")
            JOBS[job.id] = job
            run_job(job, data.get("serial"), lambda: dfm.remove_system_app(folder, package),
                    options={"reboot": bool(data.get("reboot"))})
            return self.send_json({"job": job.id})

        if path == "/api/delete":
            data = self.read_json()
            apk = resolve_apk(data.get("apk"))
            if not apk or apk.parent != UPLOAD_DIR:
                return self.send_json({"error": "Можно удалять только загруженные файлы"}, 400)
            apk.unlink()
            return self.send_json({"ok": True})

        self.send_error(HTTPStatus.NOT_FOUND)

    def handle_upload(self):
        name = self.headers.get("X-File-Name", "")
        name = unquote(name)
        name = SAFE_NAME.sub("_", Path(name).name).strip(" .") or "app"
        if not name.lower().endswith(".apk"):
            return self.send_json({"error": "Это не APK файл"}, 400)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self.send_json({"error": "Пустой файл"}, 400)
        target = UPLOAD_DIR / name
        tmp = target.with_suffix(".part")
        remaining = length
        with open(tmp, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(1 << 20, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            tmp.unlink(missing_ok=True)
            return self.send_json({"error": "Загрузка прервана"}, 400)
        os.replace(tmp, target)
        return self.send_json({"ok": True, "id": f"upload:{name}"})


def main():
    parser = argparse.ArgumentParser(description="DFM Web")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        metavar="URL",
        help="Сайт, которому можно работать через этот агент, напр. https://dfm.example.com",
    )
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    for origin in args.allow_origin:
        ALLOWED_ORIGINS.add(origin.strip().rstrip("/"))

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '') else args.host}:{args.port}"
    print("=" * 60)
    print(f"  {dfm.APP_NAME} — Web")
    print(f"  Открой в браузере: {url}")
    if ALLOWED_ORIGINS:
        print("  Разрешены сайты: " + ", ".join(sorted(ALLOWED_ORIGINS)))
    print("  Остановить: Ctrl+C")
    print("=" * 60)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")


if __name__ == "__main__":
    main()
