"use strict";

// Экран для зала: его выводят на проектор у колонок. Здесь QR, музыка, предмет и итоги.
// Управляет игрой пульт ведущего; экран сам только останавливает песню на нужной секунде.

const $ = (id) => document.getElementById(id);
const els = {
  stage: $("stage"), roomTitle: $("room-title"), round: $("round"), audio: $("audio"),
  bigQr: $("big-qr"), bigQrImg: $("big-qr-img"), bigQrLink: $("big-qr-link"), bigQrClose: $("big-qr-close"),
};

const code = roomCodeFromPath();
const qrSrc = `/api/rooms/${code}/qr.svg`;

let state = null;
let playingRound = null;
let stopSent = false;
const songBlobs = new Map();
const photoUrls = new Map();

// ---------- музыка ----------

// Песню скачиваем заранее, пока идёт сбор игроков или итоги: на старте раунда не ждём загрузку.
function loadSong(id) {
  if (!songBlobs.has(id)) {
    const p = api(`/api/admin/music/${encodeURIComponent(id)}`)
      .then((res) => res.blob())
      .then((b) => URL.createObjectURL(b));
    p.catch(() => songBlobs.delete(id));
    songBlobs.set(id, p);
  }
  return songBlobs.get(id);
}

async function playRound(s) {
  playingRound = s.round_no;
  stopSent = false;
  if (!s.song || !s.song.has_music) return;
  const url = await loadSong(s.song.id);
  if (!state || state.phase !== "music" || state.round_no !== playingRound) return;
  els.audio.src = url;
  els.audio.currentTime = 0;
  // Браузер не даёт играть звук, пока на странице ни разу не кликнули: тогда просим клик.
  await els.audio.play().catch(() => { blocked = true; reportPlayer(); });
}

els.audio.addEventListener("timeupdate", () => {
  const s = state;
  if (!s || s.phase !== "music" || !s.song || s.song.stop_at == null || stopSent) return;
  if (els.audio.currentTime >= s.song.stop_at) {
    stopSent = true;
    els.audio.pause();
    api(`/api/admin/rooms/${code}/hunt`, { method: "POST", body: {} }).catch(() => {});
  }
});

// ---------- связь с плеером на пульте ----------

let conn = null;
// Браузер не дал включить звук: песня ждёт клика по экрану.
let blocked = false;

// Пока идёт песня, экран сообщает о себе всегда, даже если файл ещё грузится:
// так пульт отличает «экран не открыт» от «песня грузится» и «звук заблокирован».
function reportPlayer() {
  if (!conn) return;
  const d = els.audio.duration;
  const ready = Boolean(els.audio.src) && els.audio.readyState >= 1;
  conn.send({
    type: "player_status",
    t: ready ? els.audio.currentTime || 0 : 0,
    duration: ready && Number.isFinite(d) ? d : null,
    paused: els.audio.paused,
    volume: els.audio.volume,
    ready,
    blocked,
  });
}

// Пока песня играет, пульт видит её положение раз в полсекунды и сразу после каждого действия.
setInterval(() => { if (state && state.phase === "music") reportPlayer(); }, 500);
els.audio.addEventListener("play", () => { blocked = false; });
for (const ev of ["play", "pause", "seeked", "volumechange", "loadedmetadata"]) {
  els.audio.addEventListener(ev, reportPlayer);
}

function onPlayerCommand(cmd) {
  if (!state || state.phase !== "music" || !els.audio.src) return;
  if (cmd.action === "play") els.audio.play().catch(() => { blocked = true; reportPlayer(); });
  else if (cmd.action === "pause") els.audio.pause();
  else if (cmd.action === "seek") els.audio.currentTime = cmd.t;
  else if (cmd.action === "volume") els.audio.volume = cmd.volume;
}

function syncAudio(s) {
  if (s.phase === "music") {
    if (playingRound !== s.round_no) playRound(s);
  } else if (!els.audio.paused) {
    els.audio.pause();
  }
  if ((s.phase === "lobby" || s.phase === "results") && s.next_song_id) loadSong(s.next_song_id).catch(() => {});
}

// ---------- картинки ----------

async function photoUrl(id) {
  if (photoUrls.has(id)) return photoUrls.get(id);
  const res = await api(`/api/admin/rooms/${code}/photo/${encodeURIComponent(id)}`);
  const url = URL.createObjectURL(await res.blob());
  photoUrls.set(id, url);
  return url;
}

function photoImg(id, alt) {
  const img = el("img", { alt });
  photoUrl(id).then((u) => { img.src = u; }).catch(() => { img.alt = ""; });
  return img;
}

// Экран перерисовывается на каждое событие раунда; один и тот же узел картинки не мигает.
let itemImg = null;
function itemPhoto(url, alt) {
  if (!itemImg || itemImg.dataset.url !== url) {
    itemImg = el("img", { class: "item-photo", src: url, alt });
    itemImg.dataset.url = url;
  }
  return itemImg;
}

// ---------- QR ----------

function openBigQr() {
  els.bigQrImg.src = qrSrc;
  els.bigQrLink.textContent = state ? shortLink(state.join_url) : "";
  els.bigQr.hidden = false;
}
function closeBigQr() { els.bigQr.hidden = true; }
els.bigQr.addEventListener("click", (e) => { if (e.target !== els.bigQrImg) closeBigQr(); });
els.bigQrClose.addEventListener("click", closeBigQr);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeBigQr(); });

// ---------- отрисовка ----------

function render(s) {
  state = s;
  applyLook(s.room);
  // До игры экран целиком отдан QR-коду: размытый фон, без карточки и плашек.
  document.getElementById("app").classList.toggle("lobby", s.phase === "lobby");
  els.roomTitle.textContent = s.room.title;
  document.title = s.room.title;
  // Плашка справа: до игры сколько набралось игроков, потом номер раунда.
  els.round.hidden = false;
  els.round.textContent = s.phase === "lobby"
    ? `Игроков: ${s.players_total}`
    : (s.phase === "finished" ? "Итоги" : `Раунд ${s.round_no} из ${s.plan.length}`);
  syncAudio(s);

  const nodes = [];
  if (s.phase === "lobby") {
    // QR во весь экран: его сканируют из дальнего конца зала.
    nodes.push(el("img", { class: "qr", src: qrSrc, alt: "QR-код для входа в игру" }));
    nodes.push(el("div", { class: "link", text: shortLink(s.join_url) }));
  } else if (s.phase === "music") {
    nodes.push(el("div", { class: "note", text: "🎵", "aria-hidden": "true" }));
    nodes.push(el("h1", { class: "headline", text: "Слушаем песню" }));
    nodes.push(el("p", { class: "sub-headline", text: "Когда музыка остановится, появится предмет" }));
  } else if (s.phase === "hunt") {
    nodes.push(el("p", { class: "sub-headline", text: "Найди и сделай селфи с предметом" }));
    if (s.item_image) nodes.push(itemPhoto(s.item_image, s.item));
    nodes.push(el("h1", { class: "item", text: s.item }));
    const timer = el("div", { class: "timer" });
    countdown(timer, s.seconds_left);
    nodes.push(timer);
  } else if (s.phase === "results") {
    nodes.push(el("h1", { class: "headline", text: s.survivors.length ? `Дальше проходят ${s.survivors.length}` : "Никто не успел, переигрываем" }));
    nodes.push(el("div", { class: "gallery" }, s.survivors.map((p) => el("figure", {}, [
      p.submission_id ? photoImg(p.submission_id, p.name) : el("div"),
      el("figcaption", { text: p.name }),
    ]))));
  } else if (s.phase === "finished") {
    nodes.push(podium(s.podium));
  }
  els.stage.replaceChildren(...nodes);
}

// ---------- пьедестал ----------

const CONFETTI = 22;
const CONFETTI_COLORS = ["#ea580c", "#f59e0b", "#ec4899", "#8b5cf6", "#0ea5e9", "#22c55e"];
let podiumNode = null;

// Места 2, 1, 3 слева направо: победитель в центре и выше всех, как в свайп-батле.
// Узел собирается один раз, иначе анимация подъёма повторялась бы на каждое событие.
function podium(entries) {
  const key = JSON.stringify(entries);
  if (podiumNode && podiumNode.dataset.key === key) return podiumNode;
  const byPlace = Object.fromEntries(entries.map((e) => [e.place, e]));
  const cols = [2, 1, 3].map((place) => {
    const e = byPlace[place];
    if (!e) return el("div", { class: `podium-col p${place} empty` });
    const photo = e.submission_id
      ? photoImg(e.submission_id, e.name)
      : el("div", { class: "podium-initial", text: e.name.slice(0, 1).toUpperCase() });
    const frame = el("div", { class: "podium-photo" }, [photo]);
    if (place === 1) {
      const burst = el("div", { class: "confetti", "aria-hidden": "true" });
      for (let i = 0; i < CONFETTI; i++) {
        const piece = el("span");
        piece.style.setProperty("--x", `${Math.round(Math.cos((i / CONFETTI) * 2 * Math.PI) * (120 + (i % 4) * 40))}px`);
        piece.style.setProperty("--y", `${Math.round(Math.sin((i / CONFETTI) * 2 * Math.PI) * (90 + (i % 3) * 40) - 60)}px`);
        piece.style.background = CONFETTI_COLORS[i % CONFETTI_COLORS.length];
        piece.style.animationDelay = `${1 + (i % 5) * 0.08}s`;
        burst.append(piece);
      }
      frame.append(burst);
    }
    return el("div", { class: `podium-col p${place}` }, [
      frame,
      el("div", { class: "podium-name", text: e.name }),
      el("div", { class: "podium-step", text: String(place), "aria-label": `${place} место` }),
    ]);
  });
  podiumNode = el("div", { class: "podium" }, cols);
  podiumNode.dataset.key = key;
  return podiumNode;
}

function roomGone() {
  els.audio.pause();
  els.round.hidden = true;
  els.stage.replaceChildren(el("h1", { class: "headline", text: "Комната закрыта" }));
}

// Браузер разрешает звук только после действия человека на странице. Хватает одного
// любого клика или клавиши за всё время, пока открыт экран: в этот момент «будим» плеер
// тишиной, и дальше песни включаются сами. Если песня уже ждала разрешения, она начинается.
const SILENCE = "data:audio/wav;base64,UklGRkQDAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YSADAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==";
let unlocked = false;

function unlockAudio() {
  if (state && state.phase === "music" && els.audio.src && els.audio.paused && blocked) {
    els.audio.play().catch(() => {});
    return;
  }
  if (unlocked || els.audio.src) return;
  unlocked = true;
  els.audio.src = SILENCE;
  els.audio.play().then(() => els.audio.pause()).catch(() => { unlocked = false; }).finally(() => {
    if (els.audio.src === SILENCE) els.audio.removeAttribute("src");
  });
}

for (const ev of ["pointerdown", "keydown", "touchstart"]) {
  document.addEventListener(ev, unlockAudio, { passive: true });
}

if (!code) {
  document.body.replaceChildren(el("main", { class: "login" }, [el("h2", { text: "Неверный адрес комнаты" })]));
} else {
  adminGate(async () => {
    try {
      render(await api(`/api/admin/rooms/${code}/state`));
    } catch (err) {
      if (err.status !== 404) throw err;
      roomGone();
      return;
    }
    conn = socket(`/ws/rooms/${code}/screen?role=hall`, null, (msg) => {
      if (msg.type === "state") render(msg);
      else if (msg.type === "player_cmd") onPlayerCommand(msg);
    }, onAdminLost, roomGone);
  });
}
