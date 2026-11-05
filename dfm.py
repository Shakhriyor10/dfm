import json
import os
import posixpath
import re
import shlex
import struct
import subprocess
import zipfile
from datetime import datetime
from time import sleep, time
from urllib.parse import quote
from pathlib import Path


APP_NAME = "DFM APK Installer"
TEMP_APK = "/data/local/tmp/dfm_install_app.apk"
DOWNLOAD_DIR = "/sdcard/Download/DFM_APK"
PRIV_APP_DIR = "/system/priv-app"
REPORT_FILE = Path(__file__).with_name("dfm_last_report.txt")
SYSTEM_APPS_FILE = Path(__file__).with_name("dfm_system_apps.json")
REPORT_LINES = []

# Известные Activity для запуска после системной установки (package -> component).
KNOWN_LAUNCH_ACTIVITIES = {
    "com.schiztech.swapps": "com.schiztech.swapps/.SettingsActivity",
}


def local_adb_command():
    local_adb = Path(__file__).with_name("adb.exe")
    if local_adb.is_file():
        return str(local_adb)
    return "adb"


ADB = local_adb_command()


def run(cmd, timeout=None):
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, -1, "", f"Timeout {timeout}s")


def adb(args, timeout=None):
    return run([ADB] + args, timeout=timeout)


def adb_shell(command):
    return adb(["shell", command])


def log_line(text=""):
    REPORT_LINES.append(str(text))


def save_report():
    header = [
        APP_NAME,
        f"Report time: {datetime.now().isoformat(timespec='seconds')}",
        "",
    ]
    REPORT_FILE.write_text("\n".join(header + REPORT_LINES), encoding="utf-8")
    print(f"\nОтчет сохранен: {REPORT_FILE}")


def print_header(title):
    lines = ["", "=" * 60, title, "=" * 60]
    for line in lines:
        print(line)
        log_line(line)


def compact_output(result):
    output = "\n".join(
        part.strip()
        for part in (result.stdout, result.stderr)
        if part and part.strip()
    )
    return output.strip()


def print_result(title, result):
    print_header(title)
    output = compact_output(result)
    if output:
        print(output)
        log_line(output)
    else:
        print("(no output)")
        log_line("(no output)")
    print(f"Exit code: {result.returncode}")
    log_line(f"Exit code: {result.returncode}")


def check_adb():
    try:
        r = adb(["version"])
        return r.returncode == 0
    except FileNotFoundError:
        return False


def check_device():
    r = adb(["devices"])
    return "\tdevice" in r.stdout


def shell_quote(value):
    return shlex.quote(str(value))


def remote_join(*parts):
    return posixpath.join(*parts).replace("\\", "/")


def remote_download_path(apk_path):
    safe_name = Path(apk_path).name.replace('"', "").replace("'", "")
    if not safe_name.lower().endswith(".apk"):
        safe_name += ".apk"
    return remote_join(DOWNLOAD_DIR, safe_name)


def external_storage_content_uri(remote_path):
    prefix = "/sdcard/"
    if remote_path.startswith(prefix):
        document_path = remote_path[len(prefix):]
    else:
        document_path = remote_path.lstrip("/")
    return "content://com.android.externalstorage.documents/document/primary%3A" + quote(
        document_path,
        safe="",
    )


def is_success(result):
    output = compact_output(result).lower()
    return result.returncode == 0 and (
        "success" in output
        or "success:" in output
        or output == ""
    )


def should_stop_after_error(result):
    output = compact_output(result).lower()
    hard_blocks = [
        "device policy",
        "securityexception",
        "user restricted",
        "install not allowed",
        "permission denied",
        "not allowed to install",
    ]
    return any(block in output for block in hard_blocks)


def intent_started(result):
    output = compact_output(result).lower()
    failure_markers = [
        "unable to resolve intent",
        "activity not started",
        "error:",
        "exception",
        "not found",
        "permission denied",
    ]
    return result.returncode == 0 and not any(marker in output for marker in failure_markers)


def run_intent_chain(title, commands):
    print_header(title)
    for step_title, command in commands:
        result = adb_shell(command)
        print_result(step_title, result)
        if intent_started(result):
            print(f"\nУспешно открыт вариант: {step_title}")
            return True
        print("Не открылось, пробуем следующий вариант...")
    return False


def diagnose_device():
    print_header("Проверка устройства")

    checks = [
        ("Пользователи", ["shell", "pm", "list", "users"]),
        ("Device Owner", ["shell", "dpm", "get-device-owner"]),
        ("Profile Owner", ["shell", "dpm", "get-profile-owner"]),
        ("Модель", ["shell", "getprop", "ro.product.model"]),
        ("Производитель", ["shell", "getprop", "ro.product.manufacturer"]),
        ("Android SDK", ["shell", "getprop", "ro.build.version.sdk"]),
    ]

    for title, cmd in checks:
        r = adb(cmd)
        print_result(title, r)


def run_system_diagnostics():
    print_header("Топ-диагностика системы")
    commands = [
        ("ADB devices", ["devices", "-l"]),
        ("Пользователи", ["shell", "pm", "list", "users"]),
        ("cmd user list", ["shell", "cmd", "user", "list"]),
        ("Device Owner", ["shell", "dpm", "get-device-owner"]),
        ("Profile Owner", ["shell", "dpm", "get-profile-owner"]),
        ("User restrictions", ["shell", "pm", "get-user-restrictions"]),
        ("Disabled packages", ["shell", "pm", "list", "packages", "-d"]),
    ]

    for title, cmd in commands:
        result = adb(cmd)
        print_result(title, result)

    shell_commands = [
        (
            "Activity для APK install",
            "cmd package query-intent-activities "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive",
        ),
        (
            "Activity для папок",
            "cmd package query-intent-activities "
            "-a android.intent.action.VIEW "
            "-t resource/folder",
        ),
        (
            "Activity для unknown sources settings",
            "cmd package query-intent-activities "
            "-a android.settings.MANAGE_UNKNOWN_APP_SOURCES",
        ),
        (
            "Пакеты установщиков и файловых менеджеров",
            "pm list packages | grep -Ei 'file|files|documents|explorer|manager|installer|permission|settings'",
        ),
    ]

    for title, command in shell_commands:
        result = adb_shell(command)
        print_result(title, result)


def enable_system_installers():
    print_header("Включаем системные установщики и файловые менеджеры")
    packages = [
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        "com.android.permissioncontroller",
        "com.android.documentsui",
        "com.google.android.documentsui",
        "com.google.android.apps.nbu.files",
        "com.sec.android.app.myfiles",
        "com.mi.android.globalFileexplorer",
        "com.huawei.hidisk",
        "com.coloros.filemanager",
        "com.transsion.filemanager",
    ]

    for package in packages:
        result = adb_shell(f"pm enable --user 0 {shell_quote(package)}")
        print_result(f"pm enable --user 0 {package}", result)

        existing = adb_shell(f"cmd package install-existing --user 0 {shell_quote(package)}")
        print_result(f"install-existing --user 0 {package}", existing)


def open_unknown_sources_settings():
    print_header("Открываем настройки установки из неизвестных источников")
    commands = [
        (
            "MANAGE_UNKNOWN_APP_SOURCES",
            "am start -a android.settings.MANAGE_UNKNOWN_APP_SOURCES",
        ),
        (
            "SECURITY_SETTINGS",
            "am start -a android.settings.SECURITY_SETTINGS",
        ),
        (
            "APPLICATION_SETTINGS",
            "am start -a android.settings.APPLICATION_SETTINGS",
        ),
        (
            "Settings app",
            "monkey -p com.android.settings 1",
        ),
    ]

    for title, command in commands:
        result = adb_shell(command)
        print_result(title, result)
        if intent_started(result):
            return True
    return False


def package_name_from_apk_path(apk_path):
    name = Path(apk_path).name.lower()
    if "morelocale" in name:
        return "jp.co.c_lis.ccl.morelocale"
    return None


def grant_post_install_permissions(apk_path):
    print_header("Post-install permissions")
    package_name = package_name_from_apk_path(apk_path)
    if not package_name:
        print("Для этого APK нет известных специальных permission-команд.")
        log_line("Для этого APK нет известных специальных permission-команд.")
        return False

    commands = [
        (
            f"Grant CHANGE_CONFIGURATION to {package_name}",
            f"pm grant {shell_quote(package_name)} android.permission.CHANGE_CONFIGURATION",
        ),
        (
            f"Check package {package_name}",
            f"pm path {shell_quote(package_name)}",
        ),
    ]

    ok = False
    for title, command in commands:
        result = adb_shell(command)
        print_result(title, result)
        ok = ok or result.returncode == 0
    return ok


def cleanup_temp():
    adb(["shell", "rm", "-f", TEMP_APK])


def push_to_temp(apk_path):
    print_header("Копируем APK во временную папку телефона")
    cleanup_temp()
    push = adb(["push", apk_path, TEMP_APK])
    print_result(f"adb push -> {TEMP_APK}", push)
    return push.returncode == 0


def copy_to_download(apk_path):
    remote_apk = remote_download_path(apk_path)

    print_header("Копируем APK в Download телефона")
    adb_shell(f"mkdir -p {shell_quote(DOWNLOAD_DIR)}")
    push = adb(["push", apk_path, remote_apk])
    print_result(f"adb push -> {remote_apk}", push)

    if push.returncode == 0:
        adb_shell(
            "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
            f"-d {shell_quote('file://' + remote_apk)}"
        )
        print(f"\nAPK сохранен здесь: {remote_apk}")
        print("Если автоустановка не откроется, открой этот файл на телефоне через файловый менеджер.")

    return remote_apk if push.returncode == 0 else None


def open_android_installer(remote_apk):
    apk_uri = f"file://{remote_apk}"
    apk_content_uri = external_storage_content_uri(remote_apk)
    diagnostic_commands = [
        (
            "Найти Activity для установки APK",
            "cmd package query-intent-activities "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive",
        ),
    ]
    intent_commands = [
        (
            "Открыть системный установщик APK через content://",
            "am start "
            "--grant-read-uri-permission "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_content_uri)}",
        ),
        (
            "Открыть системный установщик APK через file://",
            "am start "
            "--grant-read-uri-permission "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_uri)}",
        ),
        (
            "Открыть InstallStart com.android.packageinstaller через content://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.android.packageinstaller/.InstallStart "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_content_uri)}",
        ),
        (
            "Открыть InstallStart com.android.packageinstaller через file://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.android.packageinstaller/.InstallStart "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_uri)}",
        ),
        (
            "Открыть PackageInstallerActivity com.android.packageinstaller через content://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.android.packageinstaller/.PackageInstallerActivity "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_content_uri)}",
        ),
        (
            "Открыть PackageInstallerActivity com.android.packageinstaller через file://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.android.packageinstaller/.PackageInstallerActivity "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_uri)}",
        ),
        (
            "Открыть InstallStart com.google.android.packageinstaller через content://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.google.android.packageinstaller/com.android.packageinstaller.InstallStart "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_content_uri)}",
        ),
        (
            "Открыть InstallStart com.google.android.packageinstaller через file://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.google.android.packageinstaller/com.android.packageinstaller.InstallStart "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_uri)}",
        ),
        (
            "Открыть PackageInstallerActivity com.google.android.packageinstaller через content://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.google.android.packageinstaller/com.android.packageinstaller.PackageInstallerActivity "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_content_uri)}",
        ),
        (
            "Открыть PackageInstallerActivity com.google.android.packageinstaller через file://",
            "am start "
            "--grant-read-uri-permission "
            "-n com.google.android.packageinstaller/com.android.packageinstaller.PackageInstallerActivity "
            "-a android.intent.action.VIEW "
            "-t application/vnd.android.package-archive "
            f"-d {shell_quote(apk_uri)}",
        ),
    ]
    fallback_commands = [
        (
            "Открыть com.android.packageinstaller",
            "monkey -p com.android.packageinstaller 1",
        ),
        (
            "Открыть com.google.android.packageinstaller",
            "monkey -p com.google.android.packageinstaller 1",
        ),
        (
            "Открыть com.android.permissioncontroller",
            "monkey -p com.android.permissioncontroller 1",
        ),
    ]

    for title, command in diagnostic_commands:
        r = adb_shell(command)
        print_result(title, r)

    if run_intent_chain("Открываем APK: сначала content://, потом file://", intent_commands):
        return

    for title, command in fallback_commands:
        r = adb_shell(command)
        print_result(title, r)


def open_file_manager_folder(remote_apk):
    folder_uri = f"file://{DOWNLOAD_DIR}"
    apk_uri = f"file://{remote_apk}"
    download_content_uri = "content://com.android.externalstorage.documents/root/primary"
    apk_content_uri = external_storage_content_uri(remote_apk)
    commands = [
        (
            "Найти файловые менеджеры и установщики",
            "pm list packages | grep -Ei 'file|files|documents|explorer|manager|installer|permission'",
        ),
        (
            "Открыть папку DFM_APK в файловом менеджере",
            "am start "
            "-a android.intent.action.VIEW "
            f"-d {shell_quote(folder_uri)} "
            "-t resource/folder",
        ),
        (
            "Открыть папку Download",
            "am start "
            "-a android.intent.action.VIEW "
            f"-d {shell_quote('file:///sdcard/Download')} "
            "-t resource/folder",
        ),
        (
            "Открыть DocumentsUI через content URI",
            "am start "
            "-a android.intent.action.VIEW "
            f"-d {shell_quote(download_content_uri)}",
        ),
        (
            "Открыть APK через content://",
            "am start "
            "--grant-read-uri-permission "
            "-a android.intent.action.VIEW "
            f"-d {shell_quote(apk_content_uri)} "
            "-t application/vnd.android.package-archive",
        ),
        (
            "Открыть APK через file://",
            "am start "
            "--grant-read-uri-permission "
            "-a android.intent.action.VIEW "
            f"-d {shell_quote(apk_uri)} "
            "-t application/vnd.android.package-archive",
        ),
        (
            "Открыть системный DocumentsUI",
            "am start "
            "-a android.intent.action.OPEN_DOCUMENT "
            "-c android.intent.category.OPENABLE "
            "-t '*/*'",
        ),
        (
            "Открыть com.android.documentsui",
            "monkey -p com.android.documentsui 1",
        ),
        (
            "Открыть com.google.android.documentsui",
            "monkey -p com.google.android.documentsui 1",
        ),
        (
            "Открыть Files by Google",
            "monkey -p com.google.android.apps.nbu.files 1",
        ),
        (
            "Открыть Samsung My Files",
            "monkey -p com.sec.android.app.myfiles 1",
        ),
        (
            "Открыть Xiaomi File Manager",
            "monkey -p com.mi.android.globalFileexplorer 1",
        ),
        (
            "Открыть Huawei Files",
            "monkey -p com.huawei.hidisk 1",
        ),
        (
            "Открыть OPPO/Realme File Manager",
            "monkey -p com.coloros.filemanager 1",
        ),
        (
            "Открыть Transsion File Manager",
            "monkey -p com.transsion.filemanager 1",
        ),
    ]

    for title, command in commands:
        r = adb_shell(command)
        print_result(title, r)


def bounds_center(node):
    match = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
    if not match:
        return None
    left, top, right, bottom = [int(value) for value in match.groups()]
    return (left + right) // 2, (top + bottom) // 2


def find_button_center(xml, labels):
    lower_labels = [label.lower() for label in labels]
    for node in re.findall(r"<node\b[^>]*>", xml):
        lower_node = node.lower()
        if any(label in lower_node for label in lower_labels):
            center = bounds_center(node)
            if center:
                return center
    return None


def dump_current_ui():
    dump = adb_shell("uiautomator dump /sdcard/dfm_window.xml")
    print_result("uiautomator dump", dump)
    if dump.returncode != 0:
        return ""

    xml = adb_shell("cat /sdcard/dfm_window.xml")
    if xml.returncode != 0:
        print_result("cat /sdcard/dfm_window.xml", xml)
        return ""
    return xml.stdout


def tap_ui_labels(labels, attempts=8, delay=1):
    for attempt in range(1, attempts + 1):
        sleep(delay)
        xml = dump_current_ui()
        if not xml:
            continue

        center = find_button_center(xml, labels)
        if not center:
            print(f"Попытка {attempt}: нужная кнопка пока не найдена.")
            continue

        x, y = center
        tap = adb_shell(f"input tap {x} {y}")
        print_result(f"Нажать кнопку UI ({x}, {y})", tap)
        return tap.returncode == 0

    return False


def auto_confirm_install_ui():
    print_header("Автонажатие кнопки установки")
    install_labels = [
        "install",
        "установить",
        "ўрнатиш",
        "o'rnatish",
        "орнату",
        "instalar",
        "installer",
        "continue",
        "продолжить",
        "далее",
    ]
    finish_labels = [
        "done",
        "готово",
        "open",
        "открыть",
        "ok",
        "понятно",
    ]

    if tap_ui_labels(install_labels, attempts=10, delay=1):
        print("Кнопка установки нажата. Ждем завершения...")
        tap_ui_labels(finish_labels, attempts=8, delay=1)
        return True

    print(
        "Не удалось найти кнопку установки. "
        "Если на экране открыт файловый менеджер, нажми APK вручную или выбери другой метод."
    )
    return False


def install_with_session(remote_apk, options):
    option_text = " ".join(options)
    create = adb_shell(f"pm install-create {option_text}".strip())
    print_result(f"Session install-create {option_text}".strip(), create)

    output = compact_output(create)
    session_id = None
    for token in output.replace("[", " ").replace("]", " ").split():
        if token.isdigit():
            session_id = token
            break

    if not session_id:
        return create

    size = adb_shell(f"stat -c %s {shell_quote(remote_apk)}").stdout.strip()
    size_arg = f"-S {size}" if size.isdigit() else ""

    write = adb_shell(
        f"pm install-write {size_arg} {session_id} base.apk {shell_quote(remote_apk)}".strip()
    )
    print_result(f"Session install-write #{session_id}", write)

    if write.returncode != 0:
        adb_shell(f"pm install-abandon {session_id}")
        return write

    commit = adb_shell(f"pm install-commit {session_id}")
    print_result(f"Session install-commit #{session_id}", commit)
    return commit


def parse_created_user_id(result):
    output = compact_output(result)
    for token in output.replace(":", " ").replace("[", " ").replace("]", " ").split():
        if token.isdigit():
            return token
    return None


def ask_yes_no(question):
    answer = input(f"\n{question} [yes/no]: ").strip().lower()
    return answer in {"y", "yes", "д", "да"}


def try_install_in_new_user(apk_path, temp_ready):
    print_header("Fallback: новый пользователь Android")
    print(
        "Иногда это помогает, если основной пользователь ограничен политикой. "
        "Если Device Owner запретил добавление пользователей, этот способ не сработает."
    )

    if not ask_yes_no("Создать нового пользователя Android и попробовать установить APK туда?"):
        print("Пропускаем установку через нового пользователя.")
        return False

    create = adb_shell(f"pm create-user {shell_quote('DFM Installer')}")
    print_result("pm create-user DFM Installer", create)

    user_id = parse_created_user_id(create)
    if not user_id:
        print("Не удалось создать нового пользователя или получить его ID.")
        return False

    adb(["shell", "pm", "list", "users"])

    methods = [
        (
            f"adb install --user {user_id} -r",
            ["install", "--user", user_id, "-r", apk_path],
        ),
        (
            f"adb install --user {user_id} -r -d",
            ["install", "--user", user_id, "-r", "-d", apk_path],
        ),
    ]

    for title, cmd in methods:
        print(f"\nПробуем: {title}")
        r = adb(cmd)
        print_result(title, r)
        if is_success(r):
            print(f"\nГотово: приложение установлено для пользователя {user_id}.")
            switch_to_user(user_id)
            return True

    if not temp_ready:
        temp_ready = push_to_temp(apk_path)

    if temp_ready:
        pm_methods = [
            (
                f"pm install --user {user_id} -r",
                ["shell", "pm", "install", "--user", user_id, "-r", TEMP_APK],
            ),
            (
                f"pm install --user {user_id} -r -g",
                ["shell", "pm", "install", "--user", user_id, "-r", "-g", TEMP_APK],
            ),
        ]

        for title, cmd in pm_methods:
            print(f"\nПробуем: {title}")
            r = adb(cmd)
            print_result(title, r)
            if is_success(r):
                print(f"\nГотово: приложение установлено для пользователя {user_id}.")
                switch_to_user(user_id)
                return True

        session_options = [
            ["--user", user_id],
            ["--user", user_id, "-r"],
            ["--user", user_id, "-r", "-g"],
        ]

        for options in session_options:
            title = "Session API для нового пользователя: pm install-create " + " ".join(options)
            print(f"\nПробуем: {title}")
            r = install_with_session(TEMP_APK, options)
            if is_success(r):
                print(f"\nГотово: приложение установлено для пользователя {user_id}.")
                switch_to_user(user_id)
                return True

    print(
        f"\nНовый пользователь создан с ID {user_id}, но APK туда не установился. "
        f"Если он не нужен, можно удалить его командой: adb shell pm remove-user {user_id}"
    )
    return False


def switch_to_user(user_id):
    print(f"\nПробуем переключиться на пользователя {user_id}...")
    switch = adb(["shell", "am", "switch-user", user_id])
    print_result(f"am switch-user {user_id}", switch)


# --------------------------------------------------------------------------- #
#  Системная установка в /system/priv-app (нужен root-доступ adbd)
# --------------------------------------------------------------------------- #

def apk_package_name(apk_path):
    """Читает package из бинарного AndroidManifest.xml внутри APK (без aapt)."""
    try:
        with zipfile.ZipFile(apk_path) as z:
            data = z.read("AndroidManifest.xml")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None

    try:
        strings = []
        pos = 8
        while pos + 8 <= len(data):
            chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, pos)
            if chunk_size <= 0:
                break
            if chunk_type == 0x0001:  # string pool
                count, _, flags, strings_start = struct.unpack_from("<IIII", data, pos + 8)
                utf8 = bool(flags & 0x100)
                offsets = struct.unpack_from(f"<{count}I", data, pos + header_size)
                base = pos + strings_start
                for off in offsets:
                    p = base + off
                    if utf8:
                        p += 2 if data[p] & 0x80 else 1
                        n = data[p]
                        if n & 0x80:
                            n = ((n & 0x7F) << 8) | data[p + 1]
                            p += 1
                        p += 1
                        strings.append(data[p:p + n].decode("utf-8", "replace"))
                    else:
                        n = struct.unpack_from("<H", data, p)[0]
                        p += 2
                        if n & 0x8000:
                            n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", data, p)[0]
                            p += 2
                        strings.append(data[p:p + n * 2].decode("utf-16-le", "replace"))
            elif chunk_type == 0x0102:  # start element
                name_idx = struct.unpack_from("<I", data, pos + 20)[0]
                if strings[name_idx] == "manifest":
                    attr_start, attr_size, attr_count = struct.unpack_from("<HHH", data, pos + 24)
                    a = pos + 16 + attr_start
                    for i in range(attr_count):
                        _, attr_name, raw_value = struct.unpack_from("<III", data, a + i * attr_size)
                        if strings[attr_name] == "package" and raw_value != 0xFFFFFFFF:
                            return strings[raw_value]
                    return None
            pos += chunk_size
    except (struct.error, IndexError, UnicodeDecodeError):
        return None
    return None


SAFE_FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def system_folder_name(apk_path):
    """AutoKit_2023.12.06.1516.apk -> AutoKit"""
    stem = Path(apk_path).stem.split("_")[0]
    name = re.sub(r"[^A-Za-z0-9.-]", "", stem).strip(".-")
    return name or "DFMApp"


def load_system_apps():
    try:
        return json.loads(SYSTEM_APPS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_system_apps(apps):
    SYSTEM_APPS_FILE.write_text(json.dumps(apps, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_for_device(timeout=120):
    result = adb(["wait-for-device"], timeout=timeout)
    return result.returncode == 0


def wait_for_boot(timeout=180):
    print("Ждем загрузки Android...")
    deadline = time() + timeout
    if not wait_for_device(timeout):
        return False
    while time() < deadline:
        r = adb(["shell", "getprop", "sys.boot_completed"], timeout=10)
        if r.stdout.strip() == "1":
            sleep(3)
            print("Android загрузился.")
            return True
        sleep(2)
    print("Устройство не загрузилось за отведенное время.")
    return False


def reboot_device():
    print_header("Перезагрузка устройства")
    r = adb(["reboot"], timeout=30)
    print_result("adb reboot", r)
    sleep(5)
    return wait_for_boot()


def adb_root_remount(allow_reboot_question=True):
    """adb root + adb remount. Возвращает True, если /system доступен на запись."""
    for attempt in (1, 2):
        root = adb(["root"], timeout=30)
        print_result("adb root", root)
        root_out = compact_output(root).lower()
        if "cannot run as root" in root_out or "production builds" in root_out:
            print("adbd не может работать как root на этой прошивке — системная установка невозможна.")
            return False
        wait_for_device(60)

        remount = adb(["remount"], timeout=60)
        print_result("adb remount", remount)
        out = compact_output(remount).lower()

        if "reboot" in out and ("verity" in out or "now reboot" in out or "take effect" in out):
            print("Для remount нужна перезагрузка (отключена проверка verity).")
            if attempt == 1 and allow_reboot_question and ask_yes_no(
                "Перезагрузить устройство, чтобы remount заработал?"
            ):
                if not reboot_device():
                    return False
                continue
            return False

        if remount.returncode == 0 or "remount succeeded" in out:
            return True
        print("adb remount не удался.")
        return False
    return False


def launch_package(package):
    component = KNOWN_LAUNCH_ACTIVITIES.get(package)
    if component:
        r = adb_shell(f"am start -n {shell_quote(component)}")
        print_result(f"am start -n {component}", r)
        if intent_started(r):
            return True
    r = adb_shell(f"monkey -p {shell_quote(package)} -c android.intent.category.LAUNCHER 1")
    print_result(f"Запуск {package}", r)
    return r.returncode == 0


def package_installed(package):
    if not package:
        return False
    r = adb_shell(f"pm path {shell_quote(package)}")
    return r.returncode == 0 and "package:" in r.stdout


def install_as_system_app(apk_path, folder=None):
    folder = folder or system_folder_name(apk_path)
    if not SAFE_FOLDER.match(folder):
        print(f"Недопустимое имя папки: {folder}")
        return False

    remote_dir = remote_join(PRIV_APP_DIR, folder)
    remote_apk = remote_join(remote_dir, f"{folder}.apk")
    package = apk_package_name(apk_path)

    print_header("Системная установка: /system/priv-app (root + remount)")
    print(f"\nПробуем: system priv-app -> {remote_apk}")
    print(f"Пакет: {package or 'не удалось определить'}")

    if not adb_root_remount():
        return False

    steps = [
        (f"mkdir -p {remote_dir}", ["shell", "mkdir", "-p", remote_dir]),
        (f"adb push -> {remote_apk}", ["push", apk_path, remote_apk]),
        (f"chmod 755 {remote_dir}", ["shell", "chmod", "755", remote_dir]),
        (f"chmod 644 {remote_apk}", ["shell", "chmod", "644", remote_apk]),
    ]
    for title, cmd in steps:
        r = adb(cmd)
        print_result(title, r)
        if r.returncode != 0:
            print("Не удалось записать APK в /system.")
            return False

    print_result(f"ls -lh {remote_dir}", adb(["shell", "ls", "-lh", remote_dir]))

    apps = load_system_apps()
    apps[folder] = {
        "folder": folder,
        "package": package,
        "apk": Path(apk_path).name,
        "remote": remote_apk,
        "installed": datetime.now().isoformat(timespec="seconds"),
    }
    save_system_apps(apps)

    if package and package_installed(package):
        launch_package(package)

    if ask_yes_no("Перезагрузить устройство сейчас, чтобы Android подхватил системное приложение?"):
        if reboot_device() and package:
            if package_installed(package):
                print(f"\nСистемное приложение {package} зарегистрировано.")
                launch_package(package)
            else:
                print(f"\nПосле перезагрузки {package} не найден в pm. Проверь журнал устройства.")
                return False
    else:
        print("\nAPK лежит в /system/priv-app. Перезагрузи устройство, чтобы приложение появилось.")

    print(f"\nГотово: APK установлен как системный ({remote_apk}).")
    print(f"Удалить обратно: метод 29 или «Системные приложения» на сайте (папка {folder}).")
    return True


def remove_system_app(folder, package=None):
    if not SAFE_FOLDER.match(folder or ""):
        print(f"Недопустимое имя папки: {folder}")
        return False

    remote_dir = remote_join(PRIV_APP_DIR, folder)
    package = package or load_system_apps().get(folder, {}).get("package")

    print_header(f"Удаление системного приложения: {remote_dir}")
    if not adb_root_remount():
        return False

    if package:
        r = adb_shell(f"pm uninstall {shell_quote(package)}")
        print_result(f"pm uninstall {package} (обновления/данные)", r)

    r = adb(["shell", "rm", "-rf", remote_dir])
    print_result(f"rm -rf {remote_dir}", r)

    check = adb_shell(f"ls {shell_quote(remote_dir)}")
    gone = check.returncode != 0
    print_result(f"Проверка: ls {remote_dir}", check)
    if not gone:
        print("Папка все еще существует — удалить не получилось.")
        return False

    apps = load_system_apps()
    apps.pop(folder, None)
    save_system_apps(apps)

    if ask_yes_no("Перезагрузить устройство сейчас, чтобы Android забыл приложение?"):
        reboot_device()
    else:
        print("Перезагрузи устройство, чтобы изменения вступили в силу.")

    print(f"\nГотово: {remote_dir} удалена.")
    return True


INSTALL_MENU = [
    ("1", "adb install -r"),
    ("2", "adb install -r -d"),
    ("3", "adb install -r -g"),
    ("4", "adb install --user 0 -r"),
    ("5", "adb install --no-streaming -r"),
    ("6", "adb install --no-incremental -r"),
    ("7", "push + pm install -r"),
    ("8", "push + pm install -r -d"),
    ("9", "push + pm install -r -g"),
    ("10", "push + pm install --user 0 -r"),
    ("11", "push + session install-create"),
    ("12", "push + session install-create -r"),
    ("13", "push + session install-create -r -d"),
    ("14", "push + session install-create -r -g"),
    ("15", "push + session install-create --user 0 -r"),
    ("16", "new user + adb install --user <id> -r"),
    ("17", "new user + adb install --user <id> -r -d"),
    ("18", "new user + push + pm install --user <id> -r"),
    ("19", "new user + push + pm install --user <id> -r -g"),
    ("20", "new user + push + session install-create --user <id>"),
    ("21", "new user + push + session install-create --user <id> -r"),
    ("22", "new user + push + session install-create --user <id> -r -g"),
    ("23", "system app: root + remount + push to /system/priv-app"),
    ("24", "copy APK to Download, open file manager, then installer"),
    ("25", "system diagnostics: owner, restrictions, installers"),
    ("26", "enable/install-existing package installers and file managers"),
    ("27", "open unknown sources and security settings"),
    ("28", "post-install grant permissions for known APKs"),
    ("29", "remove system app from /system/priv-app (удалить обратно)"),
]


def choose_install_mode():
    print_header("Выбор метода установки")
    print("0. Автоматически попробовать все методы один за одним")
    for number, title in INSTALL_MENU:
        print(f"{number}. {title}")

    valid_choices = {"0", *[number for number, _ in INSTALL_MENU]}
    while True:
        choice = input("\nВыбери номер метода: ").strip()
        if choice in valid_choices:
            return choice
        print("Нет такого номера. Выбери пункт из списка.")


def create_new_user_for_install():
    print_header("Создание нового пользователя Android")
    print(
        "Скрипт попробует создать нового пользователя и установить APK туда. "
        "Если политика Device Owner запрещает новых пользователей, Android вернет ошибку."
    )

    if not ask_yes_no("Создать нового пользователя Android?"):
        print("Создание пользователя отменено.")
        return None

    create = adb_shell(f"pm create-user {shell_quote('DFM Installer')}")
    print_result("pm create-user DFM Installer", create)

    user_id = parse_created_user_id(create)
    if not user_id:
        print("Не удалось создать пользователя или получить его ID.")
        return None

    users = adb(["shell", "pm", "list", "users"])
    print_result("pm list users", users)
    return user_id


def run_and_report(title, cmd):
    print(f"\nПробуем: {title}")
    result = adb(cmd)
    print_result(title, result)
    if is_success(result):
        print("\nГотово: приложение установлено.")
        return True
    return False


def install_with_selected_method(apk_path, choice):
    direct_methods = {
        "1": ("adb install -r", ["install", "-r", apk_path]),
        "2": ("adb install -r -d", ["install", "-r", "-d", apk_path]),
        "3": ("adb install -r -g", ["install", "-r", "-g", apk_path]),
        "4": ("adb install --user 0 -r", ["install", "--user", "0", "-r", apk_path]),
        "5": ("adb install --no-streaming -r", ["install", "--no-streaming", "-r", apk_path]),
        "6": ("adb install --no-incremental -r", ["install", "--no-incremental", "-r", apk_path]),
    }

    if choice in direct_methods:
        title, cmd = direct_methods[choice]
        return run_and_report(title, cmd)

    if choice in {"7", "8", "9", "10", "11", "12", "13", "14", "15"}:
        if not push_to_temp(apk_path):
            return False

        pm_methods = {
            "7": ("pm install -r", ["shell", "pm", "install", "-r", TEMP_APK]),
            "8": ("pm install -r -d", ["shell", "pm", "install", "-r", "-d", TEMP_APK]),
            "9": ("pm install -r -g", ["shell", "pm", "install", "-r", "-g", TEMP_APK]),
            "10": ("pm install --user 0 -r", ["shell", "pm", "install", "--user", "0", "-r", TEMP_APK]),
        }
        session_methods = {
            "11": [],
            "12": ["-r"],
            "13": ["-r", "-d"],
            "14": ["-r", "-g"],
            "15": ["--user", "0", "-r"],
        }

        try:
            if choice in pm_methods:
                title, cmd = pm_methods[choice]
                return run_and_report(title, cmd)

            options = session_methods[choice]
            title = "Session API: pm install-create " + " ".join(options)
            print(f"\nПробуем: {title}")
            result = install_with_session(TEMP_APK, options)
            if is_success(result):
                print("\nГотово: приложение установлено.")
                return True
            return False
        finally:
            cleanup_temp()

    if choice in {"16", "17", "18", "19", "20", "21", "22"}:
        user_id = create_new_user_for_install()
        if not user_id:
            return False

        direct_user_methods = {
            "16": (
                f"adb install --user {user_id} -r",
                ["install", "--user", user_id, "-r", apk_path],
            ),
            "17": (
                f"adb install --user {user_id} -r -d",
                ["install", "--user", user_id, "-r", "-d", apk_path],
            ),
        }

        if choice in direct_user_methods:
            title, cmd = direct_user_methods[choice]
            if run_and_report(title, cmd):
                switch_to_user(user_id)
                return True
            return False

        if not push_to_temp(apk_path):
            return False

        pm_user_methods = {
            "18": (
                f"pm install --user {user_id} -r",
                ["shell", "pm", "install", "--user", user_id, "-r", TEMP_APK],
            ),
            "19": (
                f"pm install --user {user_id} -r -g",
                ["shell", "pm", "install", "--user", user_id, "-r", "-g", TEMP_APK],
            ),
        }
        session_user_methods = {
            "20": ["--user", user_id],
            "21": ["--user", user_id, "-r"],
            "22": ["--user", user_id, "-r", "-g"],
        }

        try:
            if choice in pm_user_methods:
                title, cmd = pm_user_methods[choice]
                if run_and_report(title, cmd):
                    switch_to_user(user_id)
                    return True
                return False

            options = session_user_methods[choice]
            title = "Session API для нового пользователя: pm install-create " + " ".join(options)
            print(f"\nПробуем: {title}")
            result = install_with_session(TEMP_APK, options)
            if is_success(result):
                print("\nГотово: приложение установлено.")
                switch_to_user(user_id)
                return True
            return False
        finally:
            cleanup_temp()

    if choice == "23":
        return install_as_system_app(apk_path)

    if choice == "24":
        remote_apk = copy_to_download(apk_path)
        if remote_apk:
            open_file_manager_folder(remote_apk)
            open_android_installer(remote_apk)
            auto_confirm_install_ui()
            return True
        return False

    if choice == "25":
        run_system_diagnostics()
        return False

    if choice == "26":
        enable_system_installers()
        return False

    if choice == "27":
        open_unknown_sources_settings()
        return False

    if choice == "28":
        return grant_post_install_permissions(apk_path)

    if choice == "29":
        default = system_folder_name(apk_path)
        folder = input(f"\nИмя папки в {PRIV_APP_DIR} для удаления [{default}]: ").strip() or default
        if not ask_yes_no(f"Удалить {remote_join(PRIV_APP_DIR, folder)}?"):
            return False
        remove_system_app(folder, apk_package_name(apk_path))
        return False

    return False


def install_methods(apk_path):
    results = []

    direct_methods = [
        ("adb install -r", ["install", "-r", apk_path]),
        ("adb install -r -d", ["install", "-r", "-d", apk_path]),
        ("adb install -r -g", ["install", "-r", "-g", apk_path]),
        ("adb install --user 0 -r", ["install", "--user", "0", "-r", apk_path]),
        ("adb install --no-streaming -r", ["install", "--no-streaming", "-r", apk_path]),
        ("adb install --no-incremental -r", ["install", "--no-incremental", "-r", apk_path]),
    ]

    for title, cmd in direct_methods:
        print(f"\nПробуем: {title}")
        r = adb(cmd)
        print_result(title, r)
        results.append((title, r))
        if is_success(r):
            print("\nГотово: приложение установлено.")
            return True

    temp_ready = push_to_temp(apk_path)
    if temp_ready:
        pm_methods = [
            ("pm install -r", ["shell", "pm", "install", "-r", TEMP_APK]),
            ("pm install -r -d", ["shell", "pm", "install", "-r", "-d", TEMP_APK]),
            ("pm install -r -g", ["shell", "pm", "install", "-r", "-g", TEMP_APK]),
            ("pm install --user 0 -r", ["shell", "pm", "install", "--user", "0", "-r", TEMP_APK]),
        ]

        for title, cmd in pm_methods:
            print(f"\nПробуем: {title}")
            r = adb(cmd)
            print_result(title, r)
            results.append((title, r))
            if is_success(r):
                cleanup_temp()
                print("\nГотово: приложение установлено.")
                return True

        session_options = [
            [],
            ["-r"],
            ["-r", "-d"],
            ["-r", "-g"],
            ["--user", "0", "-r"],
        ]

        for options in session_options:
            title = "Session API: pm install-create " + " ".join(options)
            print(f"\nПробуем: {title}")
            r = install_with_session(TEMP_APK, options)
            results.append((title, r))
            if is_success(r):
                cleanup_temp()
                print("\nГотово: приложение установлено.")
                return True

    if try_install_in_new_user(apk_path, temp_ready):
        cleanup_temp()
        return True

    if ask_yes_no(
        "Попробовать системную установку в /system/priv-app (adb root + remount)?"
    ):
        if install_as_system_app(apk_path):
            cleanup_temp()
            return True
    else:
        print("Пропускаем системную установку.")

    remote_apk = copy_to_download(apk_path)
    if remote_apk:
        open_file_manager_folder(remote_apk)
        open_android_installer(remote_apk)
        auto_confirm_install_ui()

    cleanup_temp()
    print_install_summary(results)
    return False


def print_install_summary(results):
    print_header("Итог")
    print("Автоматически установить APK не получилось.")
    print(
        "Скрипт попробовал прямую установку, pm install, session API, "
        "нового пользователя Android, системную установку и fallback через Download."
    )

    if any(should_stop_after_error(result) for _, result in results):
        print(
            "\nПохоже, устройство блокирует установку политикой безопасности. "
            "Такую блокировку нельзя надежно обойти через ADB без изменения настроек устройства."
        )

    print(
        "\nЧто можно сделать вручную:\n"
        "1. На телефоне открыть Files/Файлы -> Download -> DFM_APK.\n"
        "2. Нажать на APK и разрешить установку из этого источника.\n"
        "3. Если есть Device Owner/Profile Owner, снять ограничение в MDM/родительском контроле/рабочем профиле."
    )


def main():
    print("=" * 60)
    print(f"        {APP_NAME}")
    print("=" * 60)

    if not check_adb():
        print("ADB не найден. Положи adb.exe рядом с dfm.py или добавь ADB в PATH.")
        input("\nEnter для выхода...")
        return

    print("ADB найден")

    if not check_device():
        print("Телефон не найден. Проверь USB-отладку и разрешение на телефоне.")
        input("\nEnter для выхода...")
        return

    print("Устройство подключено")
    diagnose_device()

    while True:
        apk_path = input(
            "\nПеретащи APK файл сюда и нажми Enter\n"
            "Или напиши exit:\n> "
        ).strip().strip('"')

        if apk_path.lower() == "exit":
            break

        if not os.path.isfile(apk_path):
            print("Файл не найден.")
            continue

        if not apk_path.lower().endswith(".apk"):
            print("Это не APK файл.")
            continue

        choice = choose_install_mode()
        if choice == "0":
            installed = install_methods(apk_path)
        else:
            installed = install_with_selected_method(apk_path, choice)

        if installed and choice not in {"28", "29"}:
            grant_post_install_permissions(apk_path)

        save_report()

    input("\nEnter для выхода...")


if __name__ == "__main__":
    main()
