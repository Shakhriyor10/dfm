"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtSize = (b) => (b > 1 << 30 ? (b / (1 << 30)).toFixed(1) + " ГБ" : b > 1 << 20 ? (b / (1 << 20)).toFixed(1) + " МБ" : Math.max(1, Math.round(b / 1024)) + " КБ");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Адрес локального агента (dfm_web.py), если сайт открыт с сервера.
const AGENT_URL = "http://127.0.0.1:8765";
const USB = window.DFMWebUSB;

const state = { devices: [], serial: null, apks: [], apk: null, busy: false, firstDevices: true, backend: null, connectError: null };

/* ======================================================================= */
/*  Backend №1: локальный агент (dfm_web.py + adb.exe)                      */
/* ======================================================================= */
function agentBackend(base) {
  async function api(path, body) {
    const opt = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
    const r = await fetch(base + path, opt);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || r.statusText);
    return data;
  }
  const sse = (jobId) => ({
    subscribe(cb) {
      const es = new EventSource(`${base}/api/jobs/${jobId}/events`);
      es.onmessage = (m) => { const ev = JSON.parse(m.data); cb(ev); if (ev.type === "end") es.close(); };
      es.onerror = () => { es.close(); cb({ type: "end", ok: false, status: "error" }); };
    },
  });
  return {
    kind: "agent",
    label: base ? "Агент (localhost)" : "Агент",
    multiDevice: true,
    async probe() {
      // nginx на сервере отдаёт index.html на любой адрес — проверяем, что ответил именно агент
      try { const d = await api("/api/status"); return typeof d?.busy === "boolean"; } catch { return false; }
    },
    devices: () => api("/api/devices"),
    async apks() { return (await api("/api/apks")).apks; },
    iconUrl: (apk) => `${base}/api/icon?id=${encodeURIComponent(apk.id)}`,
    canDelete: (apk) => apk.source === "upload",
    removeApk: (apk) => api("/api/delete", { apk: apk.id }),
    addFile(file, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", base + "/api/upload");
        xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
        xhr.upload.onprogress = (e) => onProgress(e.loaded / e.total);
        xhr.onload = () => {
          const res = JSON.parse(xhr.responseText || "{}");
          xhr.status === 200 ? resolve(res.id) : reject(new Error(res.error || "Ошибка загрузки"));
        };
        xhr.onerror = () => reject(new Error("Ошибка загрузки"));
        xhr.send(file);
      });
    },
    methods: () => api("/api/methods"),
    async install(apk, method, serial, opts) {
      const { job } = await api("/api/install", { apk: apk.id, method, serial, allowNewUser: opts.newUser, allowSystem: opts.system, reboot: opts.reboot });
      return sse(job);
    },
    async tool(id, serial) { return sse((await api("/api/tool", { tool: id, serial })).job); },
    async systemApps() { return (await api("/api/system-apps")).apps; },
    async removeSystem(folder, pkg, serial, reboot) { return sse((await api("/api/system-remove", { folder, package: pkg, serial, reboot })).job); },
    async screen(serial) {
      const r = await fetch(`${base}/api/screen?serial=${encodeURIComponent(serial)}&t=${Date.now()}`);
      if (r.status !== 200) throw new Error("Нет снимка");
      return r.blob();
    },
    async report() { return (await api("/api/report")).text; },
    async status() { return api("/api/status"); },
  };
}

/* ======================================================================= */
/*  Backend №2: WebUSB — adb прямо в браузере                               */
/* ======================================================================= */
function webusbBackend() {
  const session = new USB.UsbSession();
  const files = []; // { id, name, size, file, iconUrl, package, source }
  let seq = 0;
  session.addEventListener("state", (e) => {
    const { state: st, lost } = e.detail;
    if (st === "ready") state.connectError = null;
    if (lost && !state.busy) toast("Телефон отключён", "bad");
    renderConnect();
    loadDevices();
  });
  navigator.usb?.addEventListener("connect", () => { if (!session.adb && session.state === "idle") session.autoConnect().catch(onConnectError); });
  navigator.usb?.addEventListener("disconnect", () => setTimeout(loadDevices, 300));
  const job = (j) => ({ subscribe: (cb) => j.subscribe(cb) });
  return {
    kind: "webusb",
    label: "Браузер (WebUSB)",
    multiDevice: false,
    session,
    async probe() { return USB?.supportStatus().ok; },
    async devices() {
      if (session.adb) {
        try { return { adb: true, devices: [await session.info()] }; } catch { return { adb: true, devices: [] }; }
      }
      const map = { connecting: "connecting", auth: "unauthorized", reconnecting: "reconnecting" };
      if (map[session.state] && session.serial) return { adb: true, devices: [{ serial: session.serial, state: map[session.state], transport: "webusb", model: session.device?.name }] };
      return { adb: true, devices: [] };
    },
    async apks() { return files; },
    iconUrl: (apk) => apk.iconUrl || "",
    canDelete: () => true,
    async removeApk(apk) { files.splice(files.indexOf(apk), 1); if (apk.iconUrl) URL.revokeObjectURL(apk.iconUrl); },
    async addFile(file, onProgress) {
      onProgress(0.3);
      const info = await USB.apkInfo(file);
      onProgress(1);
      const id = "file:" + ++seq;
      const old = files.findIndex((f) => f.name === file.name);
      if (old >= 0) files.splice(old, 1);
      files.push({ id, name: file.name, size: file.size, file, source: "browser", package: info.package, iconUrl: info.icon ? URL.createObjectURL(info.icon) : "" });
      return id;
    },
    async methods() {
      return {
        methods: [{ id: "0", title: "Автоматически: все методы по очереди" }, ...USB.INSTALL_MENU.map(([id, title]) => ({ id, title }))],
        tools: USB.TOOLS.map(([id, title]) => ({ id, title })),
      };
    },
    async install(apk, method, _serial, opts) { this.need(); return job(USB.startInstall(session, apk.file, apk.package, method, opts)); },
    async tool(id) { this.need(); return job(USB.startTool(session, id)); },
    async systemApps() { return Object.values(USB.loadSystemApps()); },
    async removeSystem(folder, pkg, _s, reboot) { this.need(); return job(USB.startRemoveSystem(session, folder, pkg, { reboot })); },
    async screen() { return session.screenshot(); },
    async report() { return USB.lastReport(); },
    async status() { return { busy: false }; },
    need() { if (!session.adb) throw new Error("Сначала подключите телефон"); },
  };
}

function onConnectError(err) {
  console.error(err);
  if (err?.name === "NotFoundError") return; // пользователь закрыл окно выбора
  state.connectError = err?.code === "BUSY" ? "busy" : err?.name === "SecurityError" ? "security" : "other";
  state.connectErrorText = err?.message || String(err);
  renderConnect();
  toast(err?.code === "BUSY" ? "USB занят программой adb на компьютере" : "Не удалось подключиться: " + (err?.message || err), "bad");
}

/* ---------------- тосты ---------------- */
function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("#toasts").append(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 400); }, 3800);
}

/* ---------------- вкладки ---------------- */
function moveInk() {
  const a = $(".tab.active"), ink = $(".tab-ink");
  ink.style.left = a.offsetLeft + "px";
  ink.style.width = a.offsetWidth + "px";
}
$$(".tab").forEach((t) => t.addEventListener("click", () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + t.dataset.tab));
  moveInk();
  if (t.dataset.tab === "report") loadReport();
}));
window.addEventListener("resize", moveInk);

/* ======================================================================= */
/*  Экран «Подключите USB»                                                 */
/* ======================================================================= */
const STEPS_USB = [
  ["Включите «Отладку по USB»", "Настройки → О телефоне → 7 раз нажмите «Номер сборки» → Для разработчиков → Отладка по USB"],
  ["Подключите телефон кабелем", "Используйте кабель с передачей данных, не только зарядкой"],
  ["Нажмите «Подключить устройство»", "В окне браузера выберите свой телефон"],
  ["Разрешите отладку на телефоне", "Отметьте «Всегда разрешать с этого компьютера» и нажмите «Разрешить»"],
];

function renderConnect() {
  const b = state.backend;
  const hero = $("#connectHero");
  if (!b) return;
  const hasDevice = state.devices.some((d) => d.state === "device");
  const st = b.kind === "webusb" ? b.session.state : null;
  const show = !hasDevice;
  hero.classList.toggle("collapsed", !show);
  $("#plugAnim").className = "plug-anim " + (st === "auth" ? "auth" : st === "connecting" || st === "reconnecting" ? "busy" : "");

  let title, steps = STEPS_USB, active = 0, note = "", actions = "";
  if (b.kind === "webusb") {
    const sup = USB.supportStatus();
    if (!sup.ok) {
      title = sup.reason === "insecure" ? "Нужно защищённое соединение (HTTPS)" : "Браузер не поддерживает WebUSB";
      steps = [
        ["Откройте сайт в Google Chrome, Microsoft Edge или Opera", "Firefox и Safari не умеют работать с USB"],
        ["Или используйте локальный агент", "Программа DFM Agent на компьютере работает в любом браузере"],
      ];
      actions = `<button class="ghost-btn" data-mode-switch="agent">Перейти на агент</button>`;
    } else if (st === "connecting") { title = "Открываем соединение…"; active = 2; }
    else if (st === "auth") { title = "Подтвердите на телефоне"; active = 3; note = "На экране телефона появилось окно «Разрешить отладку по USB?» — нажмите «Разрешить»."; }
    else if (st === "reconnecting") { title = "Телефон перезапускается…"; active = 3; note = "Ждём, пока устройство снова подключится по USB. Не отключайте кабель."; }
    else {
      title = "Подключите телефон по USB";
      actions = `<button class="big-btn connect-btn" id="connectBtn"><span class="btn-label">Подключить устройство</span><svg class="btn-ico" viewBox="0 0 24 24"><path d="M15 7v4h1v2h-3V5h2l-3-4-3 4h2v8H8v-2.07c.7-.37 1.2-1.08 1.2-1.93 0-1.21-.99-2.2-2.2-2.2S4.8 7.79 4.8 9c0 .85.5 1.56 1.2 1.93V13c0 1.11.89 2 2 2h3v3.05c-.71.37-1.2 1.1-1.2 1.95a2.2 2.2 0 0 0 4.4 0c0-.85-.49-1.58-1.2-1.95V15h3c1.11 0 2-.89 2-2v-2h1V7h-4z"/></svg><i class="shine"></i></button>`;
      if (state.connectError === "busy") {
        note = `⚠ USB занят программой <b>adb</b> на этом компьютере (adb.exe, Android Studio, dfm.py). Закройте её или выполните <code>adb kill-server</code>, затем нажмите «Подключить» ещё раз.`;
      } else if (state.connectError) {
        note = `⚠ ${esc(state.connectErrorText || "Ошибка подключения")}. На Windows может понадобиться USB-драйвер телефона.`;
      } else note = "Работает в Chrome / Edge. Ничего устанавливать не нужно — сайт общается с телефоном прямо через браузер.";
    }
  } else {
    const online = $("#adbPill").classList.contains("ok");
    if (!online) {
      title = "Запустите DFM Agent на компьютере";
      steps = [
        ["Скачайте папку DFM (dfm.py, dfm_web.py, adb.exe)", "Нужен Python 3.9+"],
        ["Запустите агент", location.protocol === "https:" && location.hostname !== "bestune-sam.uz" ? `python dfm_web.py --allow-origin ${location.origin}` : "python dfm_web.py"],
        ["Сайт подключится автоматически", "Проверяем каждые 3 секунды…"],
      ];
      active = 2;
      actions = USB?.supportStatus().ok ? `<button class="ghost-btn" data-mode-switch="webusb">Подключить через браузер (WebUSB)</button>` : "";
    } else {
      title = "Подключите телефон по USB";
      steps = [STEPS_USB[0], STEPS_USB[1], ["Разрешите отладку на телефоне", STEPS_USB[3][1]]];
      active = 1;
      note = "Агент найдёт телефон сам, как только он подключится.";
    }
  }
  $("#heroTitle").textContent = title;
  $("#heroSteps").innerHTML = steps.map(([t, d], i) => `
    <li class="${i < active ? "done" : i === active ? "now" : ""}" style="animation-delay:${i * 80}ms">
      <span class="num">${i < active ? "✓" : i + 1}</span><div><b>${esc(t)}</b><span>${d.startsWith("python ") ? `<code>${esc(d)}</code>` : esc(d)}</span></div>
    </li>`).join("");
  $("#heroActions").innerHTML = actions;
  $("#heroNote").innerHTML = note;
  $("#heroNote").hidden = !note;
  $("#connectBtn")?.addEventListener("click", async () => {
    state.connectError = null;
    try { await b.session.request(); } catch (e) { onConnectError(e); }
  });
}

document.addEventListener("click", (e) => {
  const m = e.target.closest("[data-mode-switch]")?.dataset.modeSwitch;
  if (m) { localStorage.setItem("dfm.mode.v2", m); switchMode(m); }
});

/* ---------------- переключатель режима ---------------- */
async function switchMode(kind) {
  if (state.busy) return toast("Дождитесь окончания операции", "bad");
  if (state.backend?.kind === "webusb" && kind !== "webusb") await state.backend.session.disconnect().catch(() => {});
  state.backend = kind === "webusb" ? webusbBackend() : agentBackend(SAME_ORIGIN_AGENT ? "" : AGENT_URL);
  state.devices = []; state.serial = null; state.apk = null; state.firstDevices = true;
  $("#deviceList").innerHTML = "";
  $$("#modeSwitch button").forEach((b) => b.classList.toggle("active", b.dataset.mode === kind));
  $("#drop .drop-sub").textContent = kind === "webusb" ? "Файл не загружается на сервер — читается прямо в браузере" : "Файл сохраняется в папку агента";
  await loadMethods().catch(() => {});
  await loadApks().catch(() => {});
  loadSystemApps();
  await loadDevices();
  if (kind === "webusb") state.backend.session.autoConnect().catch(onConnectError);
}

/* ======================================================================= */
/*  Устройства                                                              */
/* ======================================================================= */
const STATE_LABEL = {
  device: ["Готов", "ok"], unauthorized: ["Подтверди на телефоне", "warn"], offline: ["Offline", "bad"], recovery: ["Recovery", "warn"],
  sideload: ["Sideload", "warn"], connecting: ["Подключение…", "warn"], reconnecting: ["Переподключение…", "warn"],
};
const TRANSPORT_LABEL = { wifi: "Wi‑Fi", usb: "USB", webusb: "WebUSB" };

function deviceCard(d) {
  const [lbl, cls] = STATE_LABEL[d.state] || [d.state, "warn"];
  const name = d.model || d.serial;
  const bat = d.battery?.level;
  const st = d.storage;
  const used = st ? Math.round((st.used / st.total) * 100) : null;
  return `
    <div class="phone"><div class="scr"><div class="glow"></div></div></div>
    <div>
      <div class="dev-brand">${esc(d.manufacturer || d.brand || TRANSPORT_LABEL[d.transport] || "")}</div>
      <div class="dev-name">${esc(name)}</div>
      <div class="chips">
        <span class="chip ${cls}">● ${esc(lbl)}</span>
        ${d.android ? `<span class="chip">Android ${esc(d.android)}</span>` : ""}
        ${d.sdk ? `<span class="chip">SDK ${esc(d.sdk)}</span>` : ""}
        <span class="chip">${TRANSPORT_LABEL[d.transport] || "USB"}</span>
      </div>
      ${bat != null ? `<div class="meter-label"><span>Батарея ${d.battery.charging ? '<span class="charging">⚡</span>' : ""}</span><span>${bat}%</span></div><div class="meter"><i data-w="${bat}"></i></div>` : ""}
      ${used != null ? `<div class="meter-label"><span>Память</span><span>${fmtSize(st.used)} / ${fmtSize(st.total)}</span></div><div class="meter"><i data-w="${used}"></i></div>` : ""}
      ${d.state === "device" ? `<div class="dev-actions"><button data-act="screen">📷 Экран</button><button data-act="diagnose">🩺 Проверка</button>${d.transport === "webusb" ? '<button data-act="disconnect">⏏ Отключить</button>' : ""}</div>` : ""}
    </div>`;
}

let devicesLoading = false;
async function loadDevices(manual) {
  if (manual) { const b = $("#refreshDevices"); b.classList.remove("spin"); void b.offsetWidth; b.classList.add("spin"); }
  const backend = state.backend;
  if (!backend || devicesLoading) return;
  devicesLoading = true;
  let data;
  try { data = await backend.devices(); } catch { data = null; } finally { devicesLoading = false; }
  if (backend !== state.backend) return;
  if (!data) { setAdb(false, backend.kind === "agent" ? "Агент не найден" : "Ошибка"); state.devices = []; renderDevices({ devices: [] }); return; }
  setAdb(data.adb, backend.kind === "webusb" ? "WebUSB" : data.adb ? "ADB подключён" : "ADB не найден");
  renderDevices(data);
}

function renderDevices(data) {
  const list = $("#deviceList");
  const prev = new Map(state.devices.map((d) => [d.serial, d]));
  const now = new Map(data.devices.map((d) => [d.serial, d]));
  for (const [serial] of prev) {
    if (!now.has(serial)) {
      const el = list.querySelector(`[data-serial="${CSS.escape(serial)}"]`);
      if (el) { el.classList.add("gone"); setTimeout(() => el.remove(), 500); }
      if (!state.firstDevices && state.backend.kind === "agent") toast(`Устройство отключено: ${prev.get(serial).model || serial}`, "bad");
    }
  }
  for (const d of data.devices) {
    let el = list.querySelector(`.device[data-serial="${CSS.escape(d.serial)}"]:not(.gone)`);
    const old = prev.get(d.serial);
    const sig = JSON.stringify(d);
    if (!el) {
      el = document.createElement("div");
      el.className = "device";
      el.dataset.serial = d.serial;
      list.append(el);
      if (!state.firstDevices && d.state === "device") toast(`Найдено устройство: ${d.model || d.serial}`, "ok");
    }
    if (el.dataset.sig !== sig) {
      const img = el.querySelector(".scr img");
      el.innerHTML = deviceCard(d);
      el.dataset.sig = sig;
      if (img) el.querySelector(".scr").append(img);
      requestAnimationFrame(() => setTimeout(() => $$(".meter i", el).forEach((m) => (m.style.width = m.dataset.w + "%")), 60));
      if (old && old.state !== "device" && d.state === "device") toast(`${d.model || d.serial} готов к работе`, "ok");
    }
  }
  state.devices = data.devices;
  const ready = data.devices.filter((d) => d.state === "device");
  if (!ready.find((d) => d.serial === state.serial)) state.serial = ready[0]?.serial || null;
  $$(".device", list).forEach((el) => el.classList.toggle("selected", el.dataset.serial === state.serial));
  $("#scanner").hidden = data.devices.length > 0;
  $("#scanTitle").textContent = state.backend.kind === "webusb" ? "Ждём подключения…" : "Ищем устройства…";
  state.firstDevices = false;
  updateInstallBtn();
  renderConnect();
}

function setAdb(ok, text) {
  const p = $("#adbPill");
  p.className = "adb-pill " + (ok ? "ok" : "bad");
  p.dataset.text = text;
  const dev = state.devices.find((d) => d.serial === state.serial);
  p.querySelector("span").textContent = dev ? `${text} · ${dev.model || dev.serial}` : text;
}

$("#deviceList").addEventListener("click", async (e) => {
  const card = e.target.closest(".device");
  if (!card) return;
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (state.devices.find((d) => d.serial === card.dataset.serial)?.state === "device") {
    state.serial = card.dataset.serial;
    $$(".device").forEach((el) => el.classList.toggle("selected", el === card));
  }
  if (act === "screen") loadScreen(card);
  if (act === "diagnose") { $('.tab[data-tab="tools"]').click(); runTool("diagnose"); }
  if (act === "disconnect") { if (state.busy) return toast("Дождитесь окончания операции", "bad"); await state.backend.session.disconnect(); loadDevices(); }
});

async function loadScreen(card) {
  const scr = card.querySelector(".scr");
  let blob;
  try { blob = await state.backend.screen(card.dataset.serial); } catch { return toast("Не удалось получить снимок экрана", "bad"); }
  const url = URL.createObjectURL(blob);
  scr.querySelector("img")?.remove();
  const img = new Image();
  img.src = url;
  img.title = "Открыть в полном размере";
  img.onclick = (ev) => { ev.stopPropagation(); window.open(url); };
  scr.prepend(img);
}
$("#refreshDevices").addEventListener("click", () => loadDevices(true));

/* ======================================================================= */
/*  APK                                                                     */
/* ======================================================================= */
const PALETTE = [["#7c5cff", "#00d4ff"], ["#ff4fd8", "#7c5cff"], ["#00d4ff", "#2ee59d"], ["#ffc857", "#ff4fd8"], ["#2ee59d", "#7c5cff"]];
const hash = (s) => [...s].reduce((a, c) => (a * 31 + c.charCodeAt(0)) | 0, 7);
function iconFor(apk) {
  const [c1, c2] = PALETTE[Math.abs(hash(apk.name)) % PALETTE.length];
  const src = state.backend.iconUrl(apk);
  return `<div class="apk-ico" style="background:linear-gradient(135deg,${c1},${c2})"><span>${esc(apk.name[0].toUpperCase())}</span>${src ? `<img src="${esc(src)}" alt="" onerror="this.remove()" onload="if(!this.naturalWidth)this.remove();else this.previousElementSibling.remove()">` : ""}</div>`;
}
const SOURCE_LABEL = { upload: "загружен", local: "в папке", browser: "с компьютера" };

async function loadApks(selectId) {
  const apks = await state.backend.apks();
  state.apks = apks;
  if (selectId) state.apk = selectId;
  if (!apks.find((a) => a.id === state.apk)) state.apk = apks[0]?.id || null;
  $("#apkCount").textContent = apks.length ? `${apks.length} файл(ов)` : "";
  $("#apkGrid").innerHTML = apks.map((a, i) => `
    <div class="apk ${a.id === state.apk ? "selected" : ""}" data-id="${esc(a.id)}" style="animation-delay:${i * 50}ms">
      ${iconFor(a)}
      <div><div class="apk-name">${esc(a.name)}</div><div class="apk-size">${fmtSize(a.size)} · ${SOURCE_LABEL[a.source] || ""}${a.package ? " · " + esc(a.package) : ""}</div></div>
      ${state.backend.canDelete(a) ? `<button class="del" data-del="${esc(a.id)}" title="Убрать">✕</button>` : ""}
    </div>`).join("");
  updateInstallBtn();
  updateMethodHint();
}

$("#apkGrid").addEventListener("click", async (e) => {
  const del = e.target.closest("[data-del]");
  if (del) {
    e.stopPropagation();
    const apk = state.apks.find((a) => a.id === del.dataset.del);
    await state.backend.removeApk(apk).catch((err) => toast(err.message, "bad"));
    loadApks();
    return;
  }
  const el = e.target.closest(".apk");
  if (!el) return;
  state.apk = el.dataset.id;
  $$(".apk").forEach((x) => x.classList.toggle("selected", x === el));
  updateInstallBtn();
  updateMethodHint();
});

const drop = $("#drop");
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
$("#fileInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => { e.preventDefault(); if (!drop.contains(e.target)) addFiles(e.dataTransfer.files); });

function addFiles(files) {
  [...files].forEach(async (f) => {
    if (!f.name.toLowerCase().endsWith(".apk")) return toast(`${f.name}: это не APK`, "bad");
    const row = document.createElement("div");
    row.className = "up-item";
    row.innerHTML = `<div>${esc(f.name)} <span class="muted">0%</span></div><div class="progress"><i></i></div>`;
    $("#uploadProgress").append(row);
    const set = (p) => { row.querySelector("i").style.width = Math.round(p * 100) + "%"; row.querySelector("span").textContent = Math.round(p * 100) + "%"; };
    try {
      const id = await state.backend.addFile(f, set);
      row.querySelector(".progress").classList.add("ok");
      toast(`Добавлен: ${f.name}`, "ok");
      await loadApks(id);
    } catch (err) {
      row.querySelector(".progress").classList.add("fail");
      toast(err.message || "Ошибка", "bad");
    }
    setTimeout(() => row.remove(), 1200);
  });
}

/* ======================================================================= */
/*  Методы и инструменты                                                    */
/* ======================================================================= */
async function loadMethods() {
  const { methods, tools } = await state.backend.methods();
  const keep = $("#method").value;
  $("#method").innerHTML = methods.map((m) => `<option value="${esc(m.id)}">${m.id === "0" ? "⚡ " : m.id + ". "}${esc(m.title)}</option>`).join("");
  if (keep && methods.some((m) => m.id === keep)) $("#method").value = keep;
  const ICONS = { diagnose: "🩺", system: "🔬", installers: "🧩", unknown: "🔓" };
  const DESC = {
    diagnose: "Модель, производитель, SDK, пользователи, Device/Profile Owner",
    system: "Ограничения, отключённые пакеты, Activity для установки",
    installers: "pm enable / install-existing для установщиков и файловых менеджеров",
    unknown: "Открыть на телефоне экран «Установка из неизвестных источников»",
  };
  $("#toolGrid").innerHTML = tools.map((t, i) => `
    <button class="tool" data-tool="${esc(t.id)}" style="animation-delay:${i * 70}ms">
      <div class="ti">${ICONS[t.id] || "🛠"}</div><b>${esc(t.title)}</b><span>${esc(DESC[t.id] || "")}</span>
    </button>`).join("");
}

function updateMethodHint() {
  const m = $("#method").value, hint = $("#methodHint");
  const apk = state.apks.find((a) => a.id === state.apk);
  const folder = apk ? (apk.name.replace(/\.apk$/i, "").split("_")[0].replace(/[^A-Za-z0-9.-]/g, "") || "DFMApp") : "<папка>";
  if (m === "23") {
    hint.innerHTML = `⚠ Системная установка: <code>adb root</code> → <code>adb remount</code> → <code>/system/priv-app/${esc(folder)}/${esc(folder)}.apk</code> → <code>chmod 644</code>. Нужен root-доступ adbd (userdebug/eng прошивка или рут). Удалить обратно можно во вкладке «Инструменты → Системные приложения».`;
    hint.hidden = false;
  } else if (m === "0" && $("#allowSystem").checked) {
    hint.innerHTML = `В режиме Авто перед копированием в Download будет попытка системной установки в <code>/system/priv-app/${esc(folder)}</code>.`;
    hint.hidden = false;
  } else hint.hidden = true;
}
$("#method").addEventListener("change", updateMethodHint);
$("#allowSystem").addEventListener("change", updateMethodHint);

/* ---------------- системные приложения ---------------- */
async function loadSystemApps() {
  const apps = await state.backend.systemApps().catch(() => []);
  $("#sysList").innerHTML = apps.length ? apps.map((a, i) => `
    <div class="sys-item" style="animation-delay:${i * 60}ms">
      <div class="si">⚙</div>
      <div class="meta"><b>${esc(a.folder)}</b><span>${esc(a.package || "пакет неизвестен")} · ${esc(a.remote)} · ${esc((a.installed || "").replace("T", " "))}</span></div>
      <button class="danger-btn" data-remove="${esc(a.folder)}" data-pkg="${esc(a.package || "")}">Удалить</button>
    </div>`).join("") : `<div class="sys-empty">Пока нет приложений, установленных через DFM в /system/priv-app.</div>`;
}
async function removeSystemApp(folder, pkg, row) {
  if (!state.serial) return toast("Сначала подключи устройство", "bad");
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(folder)) return toast("Недопустимое имя папки", "bad");
  if (!confirm(`Удалить /system/priv-app/${folder} с устройства?\n\nБудет выполнено: adb root, adb remount, rm -rf.`)) return;
  let stream;
  try { stream = await state.backend.removeSystem(folder, pkg, state.serial, $("#sysReboot").checked); }
  catch (err) { return toast(err.message, "bad"); }
  showToolRun(`Удаление /system/priv-app/${folder}`);
  follow(stream, $("#toolConsole"), {
    end(ev) {
      state.busy = false; updateInstallBtn();
      $("#toolDots").classList.add("off");
      if (ev.ok) { row?.classList.add("removing"); toast(`${folder} удалён из /system`, "ok"); setTimeout(loadSystemApps, 500); }
      else toast("Удаление не удалось — смотри журнал", "bad");
    },
  });
}
$("#sysList").addEventListener("click", (e) => {
  const b = e.target.closest("[data-remove]");
  if (b) removeSystemApp(b.dataset.remove, b.dataset.pkg, b.closest(".sys-item"));
});
$("#sysRemoveManual").addEventListener("click", () => removeSystemApp($("#sysFolder").value.trim(), "", null));
$("#reloadSys").addEventListener("click", loadSystemApps);

function showToolRun(title) {
  const card = $("#toolRunCard");
  card.hidden = false;
  card.style.animation = "none"; void card.offsetWidth; card.style.animation = "";
  $("#toolTitle").textContent = title;
  $("#toolDots").classList.remove("off");
  $("#toolConsole").innerHTML = "";
  card.scrollIntoView({ behavior: "smooth", block: "start" });
  state.busy = true; updateInstallBtn();
}
$("#toolGrid").addEventListener("click", (e) => { const t = e.target.closest("[data-tool]"); if (t) runTool(t.dataset.tool); });

function updateInstallBtn() {
  const btn = $("#installBtn");
  btn.disabled = state.busy || !state.apk || !state.serial;
  $(".btn-label", btn).textContent = state.busy ? "Устанавливаем…" : !state.serial ? "Подключи устройство" : !state.apk ? "Выбери APK" : "Установить";
  btn.classList.toggle("busy", state.busy);
  const p = $("#adbPill");
  if (p.dataset.text) setAdb(p.classList.contains("ok"), p.dataset.text);
}

/* ======================================================================= */
/*  Установка                                                               */
/* ======================================================================= */
let timer = null;
$("#installBtn").addEventListener("click", async () => {
  const apk = state.apks.find((a) => a.id === state.apk);
  let stream;
  try {
    stream = await state.backend.install(apk, $("#method").value, state.serial, {
      newUser: $("#allowNewUser").checked, system: $("#allowSystem").checked, reboot: $("#reboot").checked,
    });
  } catch (err) { return toast(err.message, "bad"); }
  state.busy = true; updateInstallBtn();

  const card = $("#runCard");
  card.hidden = false;
  card.style.animation = "none"; void card.offsetWidth; card.style.animation = "";
  card.scrollIntoView({ behavior: "smooth", block: "start" });
  $("#runAnim").className = "run-anim";
  $("#runBar").parentElement.className = "progress";
  $("#runBar").style.width = "3%";
  $("#runPct").textContent = "0%";
  $("#runTitle").textContent = `${apk.name} → ${$("#method").selectedOptions[0].textContent}`;
  $("#timeline").innerHTML = "";
  $("#console").innerHTML = "";
  $("#transfer").hidden = true;
  const icon = $("#runIcon");
  icon.removeAttribute("src");
  $("#runLetter").textContent = apk.name[0].toUpperCase();
  const src = state.backend.iconUrl(apk);
  if (src) {
    const probe = new Image();
    probe.onload = () => { if (probe.naturalWidth) { icon.src = probe.src; $("#runLetter").textContent = ""; } };
    probe.src = src;
  }

  const t0 = performance.now();
  clearInterval(timer);
  timer = setInterval(() => ($("#runTime").textContent = ((performance.now() - t0) / 1000).toFixed(1) + "с"), 100);
  let current = null, pct = 3;
  const setPct = (p) => { pct = Math.max(pct, Math.min(99, p)); $("#runBar").style.width = pct + "%"; $("#runPct").textContent = Math.round(pct) + "%"; };

  follow(stream, $("#console"), {
    header(ev) {
      setStep(ev.title);
      addTl("head", ev.title);
      if (!current) setPct(pct + (99 - pct) * 0.08);
    },
    step(ev) {
      if (current) finishTl(current, false);
      current = addTl("run", ev.title);
      setStep("Пробуем: " + ev.title);
      if (ev.total > 1) setPct((ev.n / ev.total) * 95);
      else setPct(40);
    },
    transfer(ev) {
      const t = $("#transfer");
      t.hidden = ev.pct >= 100;
      t.querySelector("i").style.width = ev.pct + "%";
      t.querySelector("span").textContent = `Передача на телефон: ${ev.pct}% · ${fmtSize(ev.sent)} / ${fmtSize(ev.total)}`;
    },
    end(ev) {
      clearInterval(timer);
      state.busy = false; updateInstallBtn();
      $("#transfer").hidden = true;
      if (current) finishTl(current, ev.ok);
      $("#runAnim").classList.add(ev.ok ? "ok" : "fail");
      $("#runBar").parentElement.classList.add(ev.ok ? "ok" : "fail");
      $("#runBar").style.width = "100%";
      $("#runPct").textContent = "100%";
      setStep(ev.ok ? "Готово! Приложение установлено 🎉" : ev.status === "error" ? "Ошибка выполнения" : "Не удалось установить этим методом — попробуй другой метод или Авто");
      if (ev.ok) { toast(`${apk.name} установлен`, "ok"); confetti(); loadSystemApps(); }
      else toast("Установка не удалась — смотри журнал", "bad");
    },
  });
});

function setStep(text) {
  const el = $("#runStep");
  el.textContent = text;
  el.classList.remove("swap"); void el.offsetWidth; el.classList.add("swap");
}
function addTl(kind, text) {
  const el = document.createElement("div");
  el.className = "tl " + kind;
  el.innerHTML = `<span class="dot"></span><span>${esc(text)}</span>`;
  const tl = $("#timeline");
  tl.append(el);
  tl.scrollTop = tl.scrollHeight;
  return el;
}
function finishTl(el, ok) {
  el.className = "tl " + (ok ? "ok" : "fail");
  el.querySelector(".dot").textContent = ok ? "✓" : "✕";
}

/** Поток событий задачи — одинаковый для агента (SSE) и WebUSB. */
function follow(stream, consoleEl, handlers = {}) {
  stream.subscribe((ev) => {
    if (ev.type === "header") line(consoleEl, ev.title, "h");
    else if (ev.type === "log") line(consoleEl, ev.text);
    else if (ev.type === "exit") line(consoleEl, "Exit code: " + ev.code, ev.code === "0" ? "e0" : "e1");
    else if (ev.type === "step") line(consoleEl, "▶ Пробуем: " + ev.title, "h");
    handlers[ev.type]?.(ev);
  });
}
function line(el, text, cls = "") {
  const s = document.createElement("span");
  s.className = "ln " + cls;
  s.textContent = text;
  el.append(s);
  if (el.childElementCount > 2000) el.firstElementChild.remove();
  el.scrollTop = el.scrollHeight;
}

async function runTool(id) {
  if (!state.serial) return toast("Сначала подключи устройство", "bad");
  let stream;
  try { stream = await state.backend.tool(id, state.serial); } catch (err) { return toast(err.message, "bad"); }
  showToolRun($(`.tool[data-tool="${id}"] b`)?.textContent || id);
  follow(stream, $("#toolConsole"), {
    end(ev) {
      state.busy = false; updateInstallBtn();
      $("#toolDots").classList.add("off");
      toast(ev.status === "error" ? "Инструмент завершился с ошибкой" : "Готово", ev.status === "error" ? "bad" : "ok");
    },
  });
}

/* ---------------- отчёт ---------------- */
async function loadReport() {
  const text = await state.backend.report().catch(() => "");
  const el = $("#reportText");
  el.innerHTML = "";
  (text || "Отчёта пока нет.").split("\n").forEach((l) => {
    if (/^=+$/.test(l.trim())) return;
    line(el, l, /^Exit code: 0/.test(l) ? "e0" : /^Exit code:/.test(l) ? "e1" : "");
  });
  el.scrollTop = 0;
}
$("#reloadReport").addEventListener("click", loadReport);
$("#downloadReport").addEventListener("click", async () => {
  const text = await state.backend.report().catch(() => "");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text || ""], { type: "text/plain" }));
  a.download = "dfm_last_report.txt";
  a.click();
});

/* ---------------- фон: частицы ---------------- */
(function particles() {
  const c = $("#bg"), ctx = c.getContext("2d");
  let W, H, pts;
  const init = () => {
    W = c.width = innerWidth * devicePixelRatio; H = c.height = innerHeight * devicePixelRatio;
    pts = Array.from({ length: Math.min(90, Math.round(innerWidth / 16)) }, () => ({ x: Math.random() * W, y: Math.random() * H, vx: (Math.random() - .5) * .3, vy: (Math.random() - .5) * .3 }));
  };
  init(); addEventListener("resize", init);
  const D = 140 * devicePixelRatio;
  (function frame() {
    ctx.clearRect(0, 0, W, H);
    for (const p of pts) {
      p.x = (p.x + p.vx + W) % W; p.y = (p.y + p.vy + H) % H;
      ctx.fillStyle = "rgba(160,170,255,.5)";
      ctx.beginPath(); ctx.arc(p.x, p.y, 1.3 * devicePixelRatio, 0, 7); ctx.fill();
    }
    for (let i = 0; i < pts.length; i++) for (let j = i + 1; j < pts.length; j++) {
      const a = pts[i], b = pts[j], d = Math.hypot(a.x - b.x, a.y - b.y);
      if (d < D) { ctx.strokeStyle = `rgba(124,92,255,${(1 - d / D) * .25})`; ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); }
    }
    requestAnimationFrame(frame);
  })();
})();

/* ---------------- конфетти ---------------- */
function confetti() {
  const c = $("#confetti"), ctx = c.getContext("2d");
  c.width = innerWidth; c.height = innerHeight;
  const colors = ["#7c5cff", "#00d4ff", "#ff4fd8", "#2ee59d", "#ffc857"];
  const ps = Array.from({ length: 180 }, () => ({
    x: innerWidth / 2, y: innerHeight / 2.5, vx: (Math.random() - .5) * 18, vy: Math.random() * -16 - 4,
    s: 4 + Math.random() * 6, r: Math.random() * 6, vr: (Math.random() - .5) * .3, c: colors[(Math.random() * colors.length) | 0],
  }));
  let t = 0;
  (function f() {
    ctx.clearRect(0, 0, c.width, c.height);
    ps.forEach((p) => {
      p.vy += .45; p.vx *= .99; p.x += p.vx; p.y += p.vy; p.r += p.vr;
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.fillStyle = p.c;
      ctx.globalAlpha = Math.max(0, 1 - t / 160); ctx.fillRect(-p.s / 2, -p.s / 4, p.s, p.s / 2); ctx.restore();
    });
    if (++t < 160) requestAnimationFrame(f); else ctx.clearRect(0, 0, c.width, c.height);
  })();
}

/* ======================================================================= */
/*  Старт: выбираем режим                                                   */
/* ======================================================================= */
let SAME_ORIGIN_AGENT = false;

(async function boot() {
  moveInk();
  const splashText = $(".splash-text");
  splashText.textContent = "Определяем режим…";

  // Сайт открыт из самого агента (python dfm_web.py)?
  SAME_ORIGIN_AGENT = await agentBackend("").probe();
  const usbOk = !!USB && USB.supportStatus().ok;
  localStorage.removeItem("dfm.mode"); // старый ключ мог запомнить неверный режим
  const saved = localStorage.getItem("dfm.mode.v2"); // только явный выбор пользователя
  let mode;
  if (saved === "webusb" && usbOk) mode = "webusb";
  else if (saved === "agent") mode = "agent";
  else if (SAME_ORIGIN_AGENT) mode = "agent";
  else if (usbOk) mode = "webusb";
  else mode = "agent";

  splashText.textContent = mode === "webusb" ? "Готовим WebUSB…" : "Подключаемся к агенту…";
  try { await switchMode(mode); } catch (e) { toast("Ошибка запуска: " + e.message, "bad"); }
  setTimeout(() => { $("#splash").classList.add("hide"); moveInk(); }, 400);

  // агент опрашиваем периодически; WebUSB обновляется по событиям + редкий опрос
  setInterval(() => {
    if (document.hidden || state.busy) return;
    if (state.backend?.kind === "agent") {
      const wasOffline = !$("#adbPill").classList.contains("ok");
      loadDevices().then(() => { if (wasOffline && $("#adbPill").classList.contains("ok")) { loadMethods(); loadApks(); loadSystemApps(); } });
    } else if (state.backend?.kind === "webusb" && state.serial) loadDevices();
  }, 3000);
})();
