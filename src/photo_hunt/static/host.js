"use strict";

const VERDICT_TEXT = { checking: "проверка", accepted: "засчитано", rejected: "не засчитано", review: "решает ведущий" };

const $ = (id) => document.getElementById(id);
const els = {
  roomTitle: $("room-title"), action: $("action"), subs: $("subs"), subsTitle: $("subs-title"),
  aiToggle: $("ai-toggle"), aiNote: $("ai-note"),
  error: $("error"), planList: $("plan-list"), btnEditPlan: $("btn-edit-plan"), planForm: $("plan-form"),
  planEditor: $("plan-editor"), btnCancelPlan: $("btn-cancel-plan"),
  linkScreen: $("link-screen"), btnCopy: $("btn-copy"), btnReset: $("btn-reset"),
};

const code = roomCodeFromPath();
const roomApi = (path, opts) => api(`/api/admin/rooms/${code}${path}`, opts);

let state = null;
let songs = [];
let conn = null;
let editor = null;
const photoUrls = new Map();

async function run(action) {
  els.error.textContent = "";
  try { await action(); } catch (err) {
    els.error.textContent = err.message;
    if (err.status === 401) onAdminLost();
  }
}

function roomGone() {
  document.body.replaceChildren(el("main", { class: "login" }, [
    el("h2", { text: "Комната закрыта" }),
    el("a", { class: "btn primary", href: "/admin", text: "К списку комнат" }),
  ]));
}

async function photoUrl(id) {
  if (photoUrls.has(id)) return photoUrls.get(id);
  const res = await roomApi(`/photo/${encodeURIComponent(id)}`);
  const url = URL.createObjectURL(await res.blob());
  photoUrls.set(id, url);
  return url;
}

function photoImg(id, alt) {
  const img = el("img", { alt });
  photoUrl(id).then((u) => { img.src = u; }).catch(() => { img.alt = "нет фото"; });
  return img;
}

function button(text, cls, onClick) {
  const b = el("button", { type: "button", class: cls, text });
  b.addEventListener("click", () => run(onClick));
  return b;
}

// ---------- плеер ----------

// Плеер управляет музыкой на экране зала: сам пульт звук не играет.
// Команды и положение песни идут через сервер по тому же соединению, что и состояние игры.
const STATUS_STALE_MS = 2500;
const ICON_PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5z"/></svg>';
const ICON_PAUSE = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1.2"/><rect x="14" y="5" width="4" height="14" rx="1.2"/></svg>';
const ICON_VOLUME = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9.5v5a1 1 0 0 0 1 1h3l4.3 3.6a.8.8 0 0 0 1.3-.6V5.5a.8.8 0 0 0-1.3-.6L8 8.5H5a1 1 0 0 0-1 1z"/><path d="M16.5 8.5a5 5 0 0 1 0 7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>';

const player = (() => {
  const playBtn = el("button", { type: "button", class: "hp-play", "aria-label": "Продолжить" });
  playBtn.innerHTML = ICON_PLAY;
  const eyebrow = el("span", { class: "hp-eyebrow" });
  const title = el("strong", { class: "hp-title" });
  const item = el("span", { class: "hp-item" });
  const vol = el("input", { type: "range", min: "0", max: "1", step: "0.05", value: "1", "aria-label": "Громкость в зале" });
  const volIcon = el("span", { class: "hp-vol-icon" });
  volIcon.innerHTML = ICON_VOLUME;
  const cur = el("span", { class: "hp-time", text: "0:00" });
  const dur = el("span", { class: "hp-time", text: "–:––" });
  const seek = el("input", { type: "range", min: "0", max: "1", step: "0.1", value: "0", "aria-label": "Перемотка" });
  const stopMark = el("span", { class: "stop-mark", title: "Здесь песня остановится сама" });
  const note = el("div", { class: "hp-note" });
  const stopBtn = el("button", { type: "button", class: "primary hp-stop", text: "Стоп: показать предмет" });
  stopBtn.addEventListener("click", () => run(() => roomApi("/hunt", { method: "POST", body: {} })));
  const root = el("div", { class: "hall-player" }, [
    eyebrow,
    el("div", { class: "hp-top" }, [
      playBtn,
      el("div", { class: "hp-info" }, [title, item]),
      el("label", { class: "hp-vol" }, [volIcon, vol]),
    ]),
    el("div", { class: "hp-seek" }, [cur, el("div", { class: "hp-track" }, [seek, stopMark]), dur]),
    el("div", { class: "hp-bottom" }, [note, stopBtn]),
  ]);

  let lastAt = 0;
  let last = null;
  let dragging = false;
  let stopAt = null;
  let hallOnline = false;

  function fill(input, part) {
    input.style.setProperty("--p", `${Math.round(Math.min(1, Math.max(0, part)) * 1000) / 10}%`);
  }

  // Под полосой: что мешает играть, а если всё в порядке, когда песня остановится сама.
  function showNote() {
    const fresh = last && Date.now() - lastAt < STATUS_STALE_MS;
    const usable = hallOnline && fresh && last.ready;
    let text;
    let open = false;
    let warn = true;
    if (!hallOnline) { text = "Экран для зала не открыт"; open = true; }
    else if (!fresh || !last.ready) text = "Экран для зала загружает песню…";
    else if (last.blocked) text = "Кликни по экрану зала один раз, чтобы включился звук";
    else {
      warn = false;
      text = stopAt != null ? `Остановится сама на ${mmss(stopAt)}` : "Останови, когда прозвучит предмет";
    }
    const parts = [el("span", { text })];
    if (open) parts.push(el("a", { class: "hp-open", href: `/screen/${code}`, target: "_blank", rel: "noopener", text: "Открыть" }));
    note.replaceChildren(...parts);
    note.classList.toggle("warn", warn);
    for (const c of [playBtn, seek, vol]) c.disabled = !usable;
    root.classList.toggle("offline", !usable);
  }

  function update(st) {
    last = st;
    lastAt = Date.now();
    playBtn.innerHTML = st.paused ? ICON_PLAY : ICON_PAUSE;
    playBtn.setAttribute("aria-label", st.paused ? "Продолжить" : "Пауза");
    const d = st.duration || 0;
    if (d) {
      seek.max = String(d);
      dur.textContent = mmss(d);
    }
    if (!dragging) {
      seek.value = String(st.t);
      fill(seek, d ? st.t / d : 0);
      cur.textContent = mmss(st.t);
    }
    if (document.activeElement !== vol) {
      vol.value = String(st.volume);
      fill(vol, st.volume);
    }
    stopMark.hidden = !(d && stopAt != null);
    if (d && stopAt != null) stopMark.style.left = `${Math.min(100, (stopAt / d) * 100)}%`;
    showNote();
  }

  playBtn.addEventListener("click", () => conn && last && conn.send({ type: "player_cmd", action: last.paused ? "play" : "pause" }));
  seek.addEventListener("input", () => {
    dragging = true;
    const d = Number(seek.max) || 0;
    fill(seek, d ? Number(seek.value) / d : 0);
    cur.textContent = mmss(Number(seek.value));
  });
  seek.addEventListener("change", () => {
    dragging = false;
    if (conn) conn.send({ type: "player_cmd", action: "seek", t: Number(seek.value) });
  });
  vol.addEventListener("input", () => {
    fill(vol, Number(vol.value));
    if (conn) conn.send({ type: "player_cmd", action: "volume", volume: Number(vol.value) });
  });

  // Экран замолчал (закрыли вкладку, пропала сеть): через пару секунд показываем это.
  setInterval(showNote, 1000);
  fill(vol, 1);
  showNote();

  return {
    update,
    node(s) {
      const step = s.plan[s.plan_pos];
      eyebrow.textContent = `Раунд ${s.round_no} · играет песня`;
      title.textContent = step ? step.title : "";
      item.textContent = s.item ? `Ищут: ${s.item}` : "";
      stopAt = s.song ? s.song.stop_at : null;
      hallOnline = s.hall_online;
      showNote();
      return root;
    },
  };
})();

// ---------- главная кнопка по фазе игры ----------

function nextRoundLabel(s) {
  const step = s.plan[s.plan_pos] || s.plan[s.plan.length - 1];
  if (!step) return "Нет раундов в плане";
  return `Начать раунд ${step.no}: ${step.title}`;
}

function renderAction(s) {
  const nodes = [];
  const startNext = () => roomApi("/next", { method: "POST" });
  if (s.phase === "lobby") {
    nodes.push(el("h2", { text: `Игроков: ${s.players_total}` }));
    const b = button(nextRoundLabel(s), "primary big", startNext);
    b.disabled = s.players_total < 2;
    nodes.push(b);
    if (s.players_total < 2) nodes.push(el("span", { class: "muted", text: "Нужно хотя бы 2 игрока" }));
  } else if (s.phase === "music") {
    nodes.push(player.node(s));
  } else if (s.phase === "hunt") {
    // Предмет крупно, как на экране зала: ведущий видит его издалека и сверяет с фото.
    const timer = el("div", { class: "timer-big" });
    countdown(timer, s.seconds_left);
    nodes.push(el("div", { class: "hunt-head" }, [
      el("div", { class: "hunt-what" }, [
        el("span", { class: "hp-eyebrow", text: `Раунд ${s.round_no} · ищут` }),
        el("strong", { class: "hunt-item", text: s.item }),
      ]),
      timer,
    ]));
    nodes.push(button("Завершить раунд", "primary big", () => roomApi("/finish", { method: "POST" })));
    if (s.counts.review > 0) nodes.push(button("Засчитать все спорные", "", () => roomApi("/accept-review", { method: "POST" })));
  } else if (s.phase === "results") {
    nodes.push(el("h2", { text: s.survivors.length ? `Дальше проходят ${s.survivors.length}` : "Никто не успел, раунд переигрываем" }));
    nodes.push(button(nextRoundLabel(s), "primary big", startNext));
  } else if (s.phase === "finished") {
    nodes.push(el("h2", { text: "Игра окончена" }));
    nodes.push(el("div", { class: "plan-list" }, s.podium.map((p) => el("div", { class: p.place === 1 ? "plan-item current" : "plan-item" }, [
      el("span", { class: "no", text: String(p.place) }),
      el("strong", { text: p.name }),
    ]))));
    nodes.push(button("Начать игру заново", "primary big", resetGame));
  }
  els.action.replaceChildren(...nodes);
}

function renderPlan(s) {
  els.planList.replaceChildren(...s.plan.map((p, i) => {
    // Сыгранные раунды бледнее, текущий или следующий выделен.
    const done = s.phase === "finished" || i < s.plan_pos;
    const cls = done ? "plan-item done" : (i === s.plan_pos ? "plan-item current" : "plan-item");
    const rule = p.final ? "финал, остаётся 1" : (p.mode === "half" ? "проходит половина" : `проходят ${p.advance}`);
    return el("div", { class: cls }, [
      el("span", { class: "no", text: String(p.no) }),
      el("div", { class: "what" }, [
        el("strong", { text: p.title }),
        el("span", { class: "muted", text: `${p.item} · ${mmss(p.hunt_seconds)} на фото · ${rule}${p.has_music ? "" : " · нет музыки"}` }),
      ]),
    ]);
  }));
  els.btnEditPlan.hidden = s.phase !== "lobby" || !els.planForm.hidden;
}

// Фото игроков крупными карточками: ведущему нужно разглядеть предмет и быстро решить.
// Решённые фото (засчитано или отклонено) убираются: остаются только те, что ждут решения.
function renderSubs(s) {
  const waiting = s.phase === "hunt" ? s.submissions.filter((x) => x.verdict === "review" || x.verdict === "checking") : [];
  els.subsTitle.textContent = waiting.length ? `Фото на проверку: ${waiting.length}` : "Фото на проверку";
  if (!waiting.length) {
    els.subs.replaceChildren(el("p", { class: "muted", text: s.phase === "hunt" ? "Новых фото нет" : "Раунд не идёт" }));
    return;
  }
  els.subs.replaceChildren(...waiting.map((sub) => {
    const photo = sub.verdict === "checking"
      ? el("div", { class: "sub-photo pending", text: "Проверяем…" })
      : el("div", { class: "sub-photo" }, [photoImg(sub.id, sub.name)]);
    if (sub.verdict !== "checking") photo.addEventListener("click", () => openPhoto(sub.id, sub.name));
    const badge = el("span", { class: `badge ${sub.verdict}`, text: VERDICT_TEXT[sub.verdict] });
    const actions = el("div", { class: "actions" });
    if (s.phase === "hunt" && sub.verdict !== "checking") {
      const decide = (accept) => roomApi(`/decide/${encodeURIComponent(sub.id)}`, { method: "POST", body: { accept } });
      if (sub.verdict !== "accepted") actions.append(button("Засчитать", "ok", () => decide(true)));
      if (sub.verdict !== "rejected") actions.append(button("Отклонить", "bad", () => decide(false)));
    }
    // Причину показываем, только если её написал ИИ, а не служебное «Проверяет ведущий».
    const reason = sub.reason && sub.verdict !== "review" ? el("span", { class: "muted reason", text: sub.reason }) : null;
    return el("article", { class: `sub-card ${sub.verdict}` }, [
      photo,
      el("div", { class: "sub-meta" }, [el("strong", { text: sub.name }), el("span", { class: "muted", text: `${sub.t} с` })]),
      badge,
      ...(reason ? [reason] : []),
      actions,
    ]);
  }));
}

// Просмотр фото целиком: закрывается кликом в любом месте или Esc.
function openPhoto(id, name) {
  const img = el("img", { alt: name });
  photoUrl(id).then((u) => { img.src = u; });
  const view = el("div", { class: "photo-view", role: "dialog", "aria-label": `Фото: ${name}` }, [img]);
  const close = () => { view.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  view.addEventListener("click", close);
  document.addEventListener("keydown", onKey);
  document.body.append(view);
}

function renderAi(s) {
  els.aiToggle.checked = s.ai_available && s.ai_check;
  els.aiToggle.disabled = !s.ai_available;
  els.aiNote.hidden = s.ai_available;
}

els.aiToggle.addEventListener("change", () => run(() => roomApi("/ai", { method: "PUT", body: { enabled: els.aiToggle.checked } })));

function render(s) {
  state = s;
  applyLook(s.room);
  renderAi(s);
  els.roomTitle.textContent = s.room.title;
  document.title = `Пульт: ${s.room.title}`;
  renderAction(s);
  renderPlan(s);
  renderSubs(s);
}

// ---------- план ----------

els.btnEditPlan.addEventListener("click", () => {
  editor = planEditor(els.planEditor, songs, state.plan.map((p) => ({ song_id: p.song_id, item: p.item, mode: p.mode, advance: p.advance })));
  els.planForm.hidden = false;
  els.btnEditPlan.hidden = true;
  // Пока план правится, список раундов сверху прячем: иначе одно и то же видно дважды.
  els.planList.hidden = true;
});

els.btnCancelPlan.addEventListener("click", () => { els.planForm.hidden = true; els.planList.hidden = false; render(state); });

els.planForm.addEventListener("submit", (e) => {
  e.preventDefault();
  run(async () => {
    await roomApi("/plan", { method: "PUT", body: { rounds: await editor.value() } });
    songs = await api("/api/admin/songs");
    els.planForm.hidden = true;
    els.planList.hidden = false;
  });
});

// ---------- прочее ----------

async function resetGame() {
  const yes = await confirmDialog({
    title: "Начать игру заново?",
    text: "Все игроки и фото удалятся. QR-код останется тем же.",
    ok: "Начать заново",
    danger: true,
  });
  if (!yes) return;
  await roomApi("/reset", { method: "POST" });
  for (const u of photoUrls.values()) URL.revokeObjectURL(u);
  photoUrls.clear();
}

els.btnReset.addEventListener("click", () => run(resetGame));
els.btnCopy.addEventListener("click", () => run(async () => {
  await navigator.clipboard.writeText(state.join_url);
  els.btnCopy.textContent = "Скопировано";
}));

if (!code) {
  roomGone();
} else {
  els.linkScreen.href = `/screen/${code}`;
  adminGate(async () => {
    songs = await api("/api/admin/songs");
    try {
      render(await roomApi("/state"));
    } catch (err) {
      if (err.status !== 404) throw err;
      roomGone();
      return;
    }
    conn = socket(`/ws/rooms/${code}/screen`, null, (msg) => {
      if (msg.type === "state") render(msg);
      else if (msg.type === "player_status") player.update(msg);
    }, onAdminLost, roomGone);
  });
}
