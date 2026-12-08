"use strict";

const REFRESH_MS = 5000;

const $ = (id) => document.getElementById(id);
const els = {
  list: $("list"), create: $("create"), title: $("title"), plan: $("plan"), expires: $("expires"),
  wallpaper: $("wallpaper"), noSongs: $("no-songs"), modal: $("create-modal"), modalTitle: $("create-title"),
  submit: $("btn-submit"), btnNew: $("btn-new"), btnCloseCreate: $("btn-close-create"),
  createError: $("create-error"), error: $("error"),
};

let plan = null;
let songsCount = 0;
// Комната, которую правим; null — окно создаёт новую.
let editing = null;
let wallpaper = "music";
// Своё фото на фон выбирается в окне и загружается после сохранения.
let pendingBackground = null;
let pendingPreview = null;
// Своё фото, которое уже стоит у комнаты: остаётся, пока не выбрали другой фон.
let keptBackground = null;

async function run(action, errorEl = els.error) {
  errorEl.textContent = "";
  try { await action(); } catch (err) {
    errorEl.textContent = err.message;
    if (err.status === 401) onAdminLost();
  }
}

// ---------- даты ----------

const pad = (n) => String(n).padStart(2, "0");
const toDateInput = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

function tomorrow() {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  return toDateInput(d);
}

// Конец выбранного дня по времени ведущего; пусто — комната без срока.
function endOfDay(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59).toISOString();
}

const formatDate = (iso) => new Date(iso).toLocaleDateString("ru-RU", { day: "numeric", month: "long" });

// ---------- список ----------

function roomCard(r) {
  const host = el("a", { class: "btn primary", href: `/host/${r.code}`, text: "Пульт" });
  const screen = el("a", { class: "btn", href: `/screen/${r.code}`, target: "_blank", rel: "noopener", text: "Экран для зала" });
  // Выделена цветом: здесь меняются название, срок, оформление и фон.
  const edit = el("button", { class: "highlight", type: "button", text: "Изменить комнату" });
  edit.addEventListener("click", () => openDialog(r));
  const remove = el("button", { class: "bad", type: "button", text: "Удалить" });
  remove.addEventListener("click", async () => {
    const yes = await confirmDialog({ title: `Удалить комнату «${r.title}»?`, text: "Игроки и фото удалятся.", ok: "Удалить", danger: true });
    if (!yes) return;
    run(async () => {
      await api(`/api/admin/rooms/${r.code}`, { method: "DELETE" });
      await load();
    });
  });
  const info = [el("strong", { text: r.title })];
  if (r.expires_at) info.push(el("span", { class: "muted", text: `до ${formatDate(r.expires_at)}` }));
  return el("li", { class: "room-row" }, [
    el("div", { class: "room-title" }, info),
    el("div", { class: "room-actions" }, [host, screen, edit, remove]),
  ]);
}

async function load() {
  const rooms = await api("/api/admin/rooms");
  els.list.replaceChildren(...rooms.map(roomCard));
}

// ---------- окно комнаты: создание и правка ----------

const look = () => ({ wallpaper, background_url: pendingPreview || keptBackground });

function preview() {
  applyLook({ wallpaper, background_url: null });
  const photo = pendingPreview || keptBackground;
  if (photo) document.documentElement.style.setProperty("--wallpaper", `url("${photo}")`);
  return look();
}

function dropPhoto() {
  if (pendingPreview) URL.revokeObjectURL(pendingPreview);
  pendingBackground = null;
  pendingPreview = null;
}

function renderPicker() {
  wallpaperPicker(els.wallpaper, look(), {
    onPick: async (id) => { dropPhoto(); keptBackground = null; wallpaper = id; return preview(); },
    onUpload: async (file) => {
      if (file.size > 5 * 1024 * 1024) throw new Error("Картинка больше 5 МБ");
      dropPhoto();
      pendingBackground = file;
      pendingPreview = URL.createObjectURL(file);
      return preview();
    },
    onClear: async () => { dropPhoto(); keptBackground = null; return preview(); },
  });
}

// Без комнаты — новая; с комнатой — правка названия, фона и даты. Раунды правятся на пульте.
function openDialog(room = null) {
  editing = room;
  dropPhoto();
  els.createError.textContent = "";
  els.modalTitle.textContent = room ? "Изменить комнату" : "Новая комната";
  els.submit.textContent = room ? "Сохранить" : "Создать";
  els.title.value = room ? room.title : "";
  els.expires.min = toDateInput(new Date());
  els.expires.value = room ? (room.expires_at ? toDateInput(new Date(room.expires_at)) : "") : tomorrow();
  els.plan.hidden = Boolean(room);
  els.noSongs.hidden = Boolean(room) || songsCount > 0;
  wallpaper = room ? room.wallpaper : "music";
  keptBackground = room ? room.background_url : null;
  renderPicker();
  preview();
  els.modal.hidden = false;
  els.title.focus();
}

function closeDialog() {
  els.modal.hidden = true;
  editing = null;
  // Фон страницы возвращаем к обычному: выбранные обои относились только к комнате в окне.
  applyLook({ wallpaper: "music", background_url: null });
}

els.btnNew.addEventListener("click", () => openDialog());
els.btnCloseCreate.addEventListener("click", closeDialog);
els.modal.addEventListener("click", (e) => { if (e.target === els.modal) closeDialog(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !els.modal.hidden) closeDialog(); });

async function uploadBackground(code) {
  const form = new FormData();
  form.append("photo", pendingBackground);
  await api(`/api/admin/rooms/${code}/background`, { method: "PUT", form });
}

els.create.addEventListener("submit", (e) => {
  e.preventDefault();
  run(async () => {
    const info = { title: els.title.value, wallpaper, expires_at: endOfDay(els.expires.value) };
    if (editing) {
      const room = editing;
      await api(`/api/admin/rooms/${room.code}`, { method: "PATCH", body: info });
      if (pendingBackground) await uploadBackground(room.code);
      else if (room.background_url && !keptBackground) {
        await api(`/api/admin/rooms/${room.code}/background`, { method: "DELETE" });
      }
      closeDialog();
      await load();
      return;
    }
    const room = await api("/api/admin/rooms", {
      method: "POST",
      body: { ...info, rounds: await plan.value() },
    });
    if (pendingBackground) await uploadBackground(room.code);
    location.href = `/host/${room.code}`;
  }, els.createError);
});

adminGate(async () => {
  const songs = await api("/api/admin/songs");
  songsCount = songs.length;
  plan = planEditor(els.plan, songs, null);
  await load();
  setInterval(() => { load().catch(() => {}); }, REFRESH_MS);
});
