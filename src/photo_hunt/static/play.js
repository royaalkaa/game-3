"use strict";

const code = roomCodeFromPath();
// Токен свой у каждой комнаты: телефон может побывать в нескольких играх.
const TOKEN_KEY = `photo_hunt_token_${code}`;
const MAX_SIDE = 1024;
const JPEG_QUALITY = 0.75;

const $ = (id) => document.getElementById(id);
const els = {
  join: $("join"), joinForm: $("join-form"), name: $("name"),
  game: $("game"), title: $("title"), item: $("item"), itemPhoto: $("item-photo"), lyric: $("lyric"),
  timer: $("timer"), status: $("status"), shoot: $("shoot"), camera: $("camera"), error: $("error"),
};

let conn = null;
let lastState = null;
let uploading = false;

function showError(text) { els.error.textContent = text || ""; }

function showJoin() {
  if (conn) { conn.stop(); conn = null; }
  store.remove("localStorage", TOKEN_KEY);
  els.game.hidden = true;
  els.join.hidden = false;
}

function start(token) {
  els.join.hidden = true;
  els.game.hidden = false;
  els.title.textContent = "Подключаемся…";
  conn = socket(`/ws/rooms/${code}/player`, token, onMessage, showJoin, showClosed);
}

function showClosed() {
  if (conn) { conn.stop(); conn = null; }
  store.remove("localStorage", TOKEN_KEY);
  els.join.hidden = true;
  els.game.hidden = false;
  els.item.hidden = true;
  els.itemPhoto.hidden = true;
  els.lyric.hidden = true;
  els.shoot.hidden = true;
  countdown(els.timer, null);
  els.title.textContent = "Комната закрыта или не найдена";
  setStatus("Отсканируй QR-код на экране зала ещё раз", "");
}

function onMessage(msg) {
  if (msg.type === "reset") { showJoin(); showError("Ведущий начал новую игру, зайди заново"); return; }
  if (msg.type === "state") { lastState = msg; render(msg); }
}

function setStatus(text, tone) {
  els.status.textContent = text;
  els.status.className = "status" + (tone ? " " + tone : "");
}

function render(s) {
  const me = s.me;
  applyLook(s.room);
  const showItem = Boolean(s.item);
  els.item.hidden = !showItem;
  els.item.textContent = s.item || "";
  // Тот же адрес не переприсваиваем: иначе картинка мигает на каждое обновление.
  els.itemPhoto.hidden = !(showItem && s.item_image);
  if (s.item_image && els.itemPhoto.getAttribute("src") !== s.item_image) els.itemPhoto.src = s.item_image;
  els.itemPhoto.alt = s.item || "";
  els.lyric.hidden = !(showItem && s.lyric);
  els.lyric.textContent = s.lyric || "";
  els.shoot.hidden = true;
  countdown(els.timer, s.phase === "hunt" ? s.seconds_left : null);

  if (s.phase === "finished") {
    const place = me.final_place;
    els.title.textContent = place === 1 ? "Ты победил!" : (place ? `Ты на ${place} месте!` : `Победитель: ${s.winner}`);
    setStatus(place ? "Поздравляем!" : "Спасибо за игру", place ? "ok" : "");
    return;
  }
  if (!me.alive) {
    els.title.textContent = "Ты выбыл";
    setStatus("Смотри, кто победит", "");
    return;
  }
  if (s.phase === "lobby") {
    els.title.textContent = `${me.name}, ты в игре`;
    setStatus("Ждём старта", "");
  } else if (s.phase === "music") {
    els.title.textContent = "Слушай песню";
    setStatus("Когда музыка остановится, здесь появится предмет", "");
  } else if (s.phase === "hunt") {
    els.title.textContent = "Найди и сделай селфи с предметом";
    renderHunt(s);
  } else if (s.phase === "results") {
    els.title.textContent = "Ты прошёл дальше!";
    setStatus("Готовься к следующему раунду", "ok");
  }
}

function renderHunt(s) {
  const v = s.me.verdict;
  const timeUp = s.seconds_left !== null && s.seconds_left <= 0;
  // Место и число проходящих игроку не показываем: только «отправлено» или отказ с пересъёмкой.
  if (uploading) {
    setStatus("Отправляем фото…", "");
  } else if (v === "accepted" || v === "checking" || v === "review") {
    setStatus("Фото отправлено", "ok");
  } else {
    // Точку в конце причины от ИИ убираем, иначе выходит «предмет.. Попробуй ещё!».
    if (v === "rejected") setStatus(`Не засчитано: ${s.me.reason.replace(/[.\s]+$/, "")}. Попробуй ещё!`, "bad");
    else setStatus("", "");
    els.shoot.hidden = timeUp;
    // «Время вышло» уже пишет таймер: строку статуса не дублируем.
    if (timeUp) setStatus("", "");
  }
}

async function compress(file) {
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return new Promise((resolve, reject) => {
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Не удалось обработать фото"))), "image/jpeg", JPEG_QUALITY);
  });
}

els.shoot.addEventListener("click", () => { showError(""); els.camera.click(); });

els.camera.addEventListener("change", async () => {
  const file = els.camera.files && els.camera.files[0];
  els.camera.value = "";
  if (!file) return;
  uploading = true;
  if (lastState) render(lastState);
  try {
    const blob = await compress(file);
    const form = new FormData();
    form.append("photo", blob, "photo.jpg");
    await api(`/api/rooms/${code}/photo`, {
      method: "POST", form,
      headers: { "X-Player-Token": store.get("localStorage", TOKEN_KEY) || "" },
    });
  } catch (err) {
    if (err.status === 404) { showClosed(); return; }
    showError(err.message);
    if (err.status === 401) showJoin();
  } finally {
    uploading = false;
    if (lastState) render(lastState);
  }
});

els.joinForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  showError("");
  try {
    const { token } = await api(`/api/rooms/${code}/join`, { method: "POST", body: { name: els.name.value } });
    store.set("localStorage", TOKEN_KEY, token);
    start(token);
  } catch (err) {
    if (err.status === 404) showClosed(); else showError(err.message);
  }
});

async function boot() {
  if (!code) { showClosed(); return; }
  const saved = store.get("localStorage", TOKEN_KEY);
  if (saved) { start(saved); return; }
  try {
    const room = await api(`/api/rooms/${code}`);
    applyLook(room);
    showJoin();
  } catch (err) {
    if (err.status === 404) showClosed(); else { showJoin(); showError(err.message); }
  }
}

boot();
