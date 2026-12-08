"use strict";

const store = {
  get(area, key) {
    try { return window[area].getItem(key); } catch { return null; }
  },
  set(area, key, value) {
    try { window[area].setItem(key, value); } catch { /* приватный режим: работаем без сохранения */ }
  },
  remove(area, key) {
    try { window[area].removeItem(key); } catch { /* см. выше */ }
  },
};

async function api(path, { method = "GET", body, headers = {}, form } = {}) {
  const init = { method, headers: { ...headers } };
  if (form) {
    init.body = form;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = "Что-то пошло не так, попробуй ещё раз";
    try {
      const data = await res.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch { /* ответ без JSON */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  if (res.status === 204) return null;
  const type = res.headers.get("content-type") || "";
  return type.includes("application/json") ? res.json() : res;
}

// Код комнаты из адреса вида /play/ABC123, /screen/ABC123 или /host/ABC123.
function roomCodeFromPath() {
  const m = /^\/(?:play|screen|host)\/([A-Za-z0-9]{6})\/?$/.exec(location.pathname);
  return m ? m[1].toUpperCase() : null;
}

// 90 → «1:30»: так время на фото понятнее, чем в секундах.
function mmss(seconds) {
  if (seconds == null) return "—";
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function shortLink(url) {
  return url.replace(/^https?:\/\//, "");
}

// Готовые обои, те же, что в игре «Давай познакомимся». Цвет виден, пока картинка грузится.
const WALLPAPERS = [
  // По теме игры: пластинки, ноты и видоискатель.
  { id: "music", title: "Музыка", color: "#ffe2ee" },
  { id: "sunset", title: "Закат", color: "#fbc6c0" },
  { id: "peach", title: "Персик", color: "#ffe0cc" },
  { id: "ocean", title: "Океан", color: "#c4e4f7" },
  { id: "pastel", title: "Пастель", color: "#d4b6ff" },
];

function wallpaperUrl(id) {
  return `/static/wallpapers/${id}.svg`;
}

// Фон комнаты: своё фото ведущего или выбранные обои. Одинаковый на экране, пульте и телефонах.
function applyLook(look) {
  const root = document.documentElement.style;
  const wp = WALLPAPERS.find((w) => w.id === look.wallpaper) || WALLPAPERS[0];
  // Адрес берём только со своего API: чужая строка в стиль не попадёт.
  const custom = look.background_url && look.background_url.startsWith("/api/rooms/") ? look.background_url : null;
  root.setProperty("--wallpaper", `url("${custom || wallpaperUrl(wp.id)}")`);
  root.setProperty("--wallpaper-color", wp.color);
}

// Редактор плана: сколько раундов, песня и предмет в каждом, сколько проходят дальше.
// Последний раунд всегда финал: в нём остаётся один победитель.
// Вместо песни из списка можно выбрать «Своя песня…» и загрузить файл прямо здесь.
const OWN_SONG = "__own__";

function planEditor(container, songs, initial) {
  const byId = Object.fromEntries(songs.map((s) => [s.id, s]));
  const countInput = el("input", { type: "number", min: "1", max: "20", value: String(initial?.length || Math.min(3, Math.max(1, songs.length))) });
  const rowsBox = el("div", { class: "plan" });
  container.replaceChildren(
    el("label", { class: "plan-count" }, ["Сколько раундов", countInput]),
    rowsBox,
  );
  let rows = (initial || []).map((r) => ({ ...r, item: r.item || byId[r.song_id]?.item || "" }));

  function songOptions(selected) {
    const opts = songs.map((s) => {
      const o = el("option", { value: s.id, text: s.title });
      if (s.id === selected) o.selected = true;
      return o;
    });
    const own = el("option", { value: OWN_SONG, text: "Своя песня…" });
    if (selected === OWN_SONG) own.selected = true;
    return [...opts, own];
  }

  function render() {
    const n = Math.max(1, Math.min(20, Number(countInput.value) || 1));
    while (rows.length < n) {
      const s = songs[rows.length % Math.max(1, songs.length)];
      rows.push({ song_id: s ? s.id : OWN_SONG, item: s ? s.item : "", mode: "half", advance: null, file: null });
    }
    rows = rows.slice(0, n);
    rowsBox.replaceChildren(...rows.map((r, i) => {
      const final = i === rows.length - 1;
      const song = el("select", { class: "plan-song", "aria-label": `Песня раунда ${i + 1}` }, songOptions(r.song_id));
      const item = el("input", { class: "plan-item-input", maxlength: "60", placeholder: "Что ищем", "aria-label": `Предмет раунда ${i + 1}`, value: r.item });
      item.addEventListener("input", () => { r.item = item.value; });
      const file = el("input", { type: "file", accept: "audio/*", "aria-label": `Файл песни раунда ${i + 1}` });
      const fileLine = el("label", { class: "own-file" }, ["Файл песни: ", file]);
      fileLine.hidden = r.song_id !== OWN_SONG;
      file.addEventListener("change", () => { r.file = file.files[0] || null; });
      song.addEventListener("change", () => {
        r.song_id = song.value;
        // Предмет подставляется из песни; для своей песни его вписывают сами.
        r.item = r.song_id === OWN_SONG ? "" : byId[r.song_id].item;
        item.value = r.item;
        fileLine.hidden = r.song_id !== OWN_SONG;
        if (r.song_id === OWN_SONG) item.focus();
      });
      // Две строки на раунд: номер и песня, под ними предмет и кто проходит.
      const cells = [el("span", { class: "no", text: String(i + 1) }), song, item];
      const rule = el("div", { class: "plan-rule" });
      cells.push(rule);
      if (final) {
        rule.append(el("span", { class: "final-note", text: "Финал: 1 победитель" }));
      } else {
        const mode = el("select", { "aria-label": `Кто проходит после раунда ${i + 1}` }, [
          el("option", { value: "half", text: "Проходит половина" }),
          el("option", { value: "fixed", text: "Проходит число" }),
        ]);
        mode.value = r.mode;
        const num = el("input", { type: "number", min: "1", placeholder: "число", "aria-label": "Сколько проходят", value: r.advance ? String(r.advance) : "" });
        num.hidden = r.mode !== "fixed";
        mode.addEventListener("change", () => { r.mode = mode.value; num.hidden = r.mode !== "fixed"; });
        num.addEventListener("input", () => { r.advance = Number(num.value) || null; });
        rule.append(mode, num);
      }
      cells.push(fileLine);
      return el("div", { class: "plan-row" }, cells);
    }));
  }

  countInput.addEventListener("input", render);
  render();
  return {
    // Раунды для API. Свои песни сначала загружаются в общий список песен.
    async value() {
      const out = [];
      for (const [i, r] of rows.entries()) {
        const item = r.item.trim();
        if (!item) throw new Error(`Впиши предмет в раунде ${i + 1}`);
        let songId = r.song_id;
        if (songId === OWN_SONG) {
          if (!r.file) throw new Error(`Выбери файл песни в раунде ${i + 1}`);
          const title = r.file.name.replace(/\.[^.]+$/, "").slice(0, 120) || "Своя песня";
          const created = await api("/api/admin/songs", { method: "POST", body: { title, item } });
          const form = new FormData();
          form.append("music", r.file);
          await api(`/api/admin/songs/${encodeURIComponent(created.id)}/music`, { method: "PUT", form });
          // Повторное сохранение не загрузит файл второй раз.
          r.song_id = songId = created.id;
          byId[created.id] = created;
          r.file = null;
        }
        const final = i === rows.length - 1;
        out.push({
          song_id: songId,
          item: item === byId[songId]?.item ? null : item,
          mode: final ? "half" : r.mode,
          advance: !final && r.mode === "fixed" ? r.advance : null,
        });
      }
      return out;
    },
  };
}

// Выбор фона комнаты: обои или своё фото. Обработчики возвращают новый вид комнаты.
function wallpaperPicker(container, look, { onPick, onUpload, onClear }) {
  const error = el("p", { class: "error", role: "alert" });
  const handle = (promise) => promise.then(render).catch((err) => { error.textContent = err.message; });
  function render(current) {
    error.textContent = "";
    const custom = Boolean(current.background_url);
    const buttons = WALLPAPERS.map((w) => {
      const b = el("button", { type: "button", "aria-pressed": String(!custom && current.wallpaper === w.id), text: w.title });
      b.style.backgroundImage = `url("${wallpaperUrl(w.id)}")`;
      b.style.backgroundColor = w.color;
      b.addEventListener("click", () => handle(onPick(w.id)));
      return b;
    });
    const file = el("input", { type: "file", accept: "image/jpeg,image/png,image/webp", hidden: "" });
    file.addEventListener("change", () => {
      const f = file.files && file.files[0];
      file.value = "";
      if (f) handle(onUpload(f));
    });
    const upload = el("button", { type: "button", class: "upload", "aria-pressed": String(custom), text: "Своё фото" });
    if (custom) {
      upload.style.backgroundImage = `url("${current.background_url}")`;
    }
    upload.addEventListener("click", () => file.click());
    // Без onUpload (комната ещё не создана) своё фото не предлагаем: грузить его пока некуда.
    const nodes = [el("div", { class: "wallpapers" }, onUpload ? [...buttons, upload] : buttons), file];
    if (custom && onClear) {
      const clear = el("button", { type: "button", text: "Убрать своё фото" });
      clear.addEventListener("click", () => handle(onClear()));
      nodes.push(clear);
    }
    container.replaceChildren(...nodes, error);
  }
  render(look);
}

// Вход ведущего общий для всех страниц: сессия живёт в cookie, пароль в браузере не хранится.
// enter() грузит страницу; если сервер ответил 401, показываем форму и после входа пробуем снова.
function adminGate(enter) {
  const form = document.getElementById("login");
  const input = document.getElementById("host-token");
  const error = document.getElementById("login-error");
  const app = document.getElementById("app");

  async function tryEnter() {
    await enter();
    form.hidden = true;
    app.hidden = false;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    error.textContent = "";
    try {
      await api("/api/admin/login", { method: "POST", body: { password: input.value } });
      input.value = "";
      await tryEnter();
    } catch (err) {
      error.textContent = err.message;
    }
  });

  tryEnter().catch((err) => {
    if (err.status !== 401) error.textContent = err.message;
    app.hidden = true;
    form.hidden = false;
    input.focus();
  });
}

function onAdminLost() {
  // Сессия кончилась или сервер перезапущен: заново показываем вход.
  location.reload();
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") node.textContent = v;
    else if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const c of children) node.append(c);
  return node;
}

// token = null: экран ведущего, вход по cookie, первым сообщением ничего не шлём.
function socket(path, token, onMessage, onAuthFailed, onClosed) {
  let delay = 500;
  let stopped = false;
  let ws;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}${path}`);
    ws.onopen = () => { delay = 500; if (token) ws.send(JSON.stringify({ token })); };
    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.type === "auth_failed") { stopped = true; onAuthFailed(); return; }
      if (msg.type === "closed") { stopped = true; onClosed(); return; }
      onMessage(msg);
    };
    ws.onclose = () => {
      if (stopped) return;
      setTimeout(connect, delay);
      delay = Math.min(delay * 2, 5000);
    };
  }
  connect();
  return {
    stop() { stopped = true; ws.close(); },
    // Отправка по тому же соединению; пока оно переподключается, сообщение теряется.
    send(obj) { if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj)); },
  };
}

// Подтверждение в стиле сайта вместо системного окна браузера.
// Возвращает true, если нажали главную кнопку; Esc и клик мимо окна считаются отменой.
function confirmDialog({ title, text = "", ok = "OK", danger = false }) {
  return new Promise((resolve) => {
    const okBtn = el("button", { type: "button", class: danger ? "primary danger" : "primary", text: ok });
    const cancelBtn = el("button", { type: "button", text: "Отмена" });
    const box = el("div", { class: "card dialog", role: "alertdialog", "aria-modal": "true", "aria-label": title }, [
      el("h2", { text: title }),
      ...(text ? [el("p", { class: "muted", text })] : []),
      el("div", { class: "dialog-actions" }, [cancelBtn, okBtn]),
    ]);
    const overlay = el("div", { class: "modal dialog-overlay" }, [box]);
    const finish = (answer) => {
      overlay.remove();
      document.removeEventListener("keydown", onKey);
      resolve(answer);
    };
    const onKey = (e) => {
      if (e.key === "Escape") finish(false);
      if (e.key === "Enter") finish(true);
    };
    okBtn.addEventListener("click", () => finish(true));
    cancelBtn.addEventListener("click", () => finish(false));
    overlay.addEventListener("click", (e) => { if (e.target === overlay) finish(false); });
    document.addEventListener("keydown", onKey);
    document.body.append(overlay);
    okBtn.focus();
  });
}

function countdown(el, secondsLeft) {
  if (el._timer) clearInterval(el._timer);
  if (secondsLeft == null) { el.hidden = true; return; }
  const end = performance.now() + secondsLeft * 1000;
  const tick = () => {
    const left = Math.max(0, Math.ceil((end - performance.now()) / 1000));
    el.textContent = left > 0 ? `${left} с` : "Время вышло";
    if (left === 0) clearInterval(el._timer);
  };
  el.hidden = false;
  tick();
  el._timer = setInterval(tick, 250);
}
