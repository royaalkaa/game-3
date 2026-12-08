"use strict";

const TEST_LEAD_S = 6;

const $ = (id) => document.getElementById(id);
const els = {
  list: $("list"), btnNew: $("btn-new"), form: $("form"), formTitle: $("form-title"),
  title: $("title"), item: $("item"), lyric: $("lyric"), stopAt: $("stop-at"), huntSeconds: $("hunt-seconds"), music: $("music"), image: $("image"), imagePreview: $("image-preview"),
  player: $("player"), audio: $("audio"), btnMark: $("btn-mark"), btnTest: $("btn-test"),
  btnDelete: $("btn-delete"), saved: $("saved"), error: $("error"),
};

let songs = [];
let current = null;
let testStop = null;

async function run(action) {
  els.error.textContent = "";
  els.saved.textContent = "";
  try { await action(); } catch (err) {
    els.error.textContent = err.message;
    if (err.status === 401) onAdminLost();
  }
}

function formatStop(s) {
  return s.stop_at == null ? "стоп вручную" : `стоп на ${s.stop_at} с`;
}

function renderList() {
  if (!songs.length) {
    els.list.replaceChildren(el("p", { class: "muted", text: "Песен пока нет" }));
    return;
  }
  els.list.replaceChildren(...songs.map((s) => {
    const btn = el("button", { type: "button", class: s.id === (current && current.id) ? "song active" : "song" }, [
      el("strong", { text: s.title }),
      el("span", { class: "muted", text: `${s.item} · ${mmss(s.hunt_seconds)} на фото · ${formatStop(s)}${s.has_music ? "" : " · нет файла"}${s.has_image ? "" : " · нет фото"}` }),
    ]);
    btn.addEventListener("click", () => run(() => select(s)));
    return btn;
  }));
}

function setAudio(blobUrl) {
  if (els.audio.src) URL.revokeObjectURL(els.audio.src);
  if (blobUrl) els.audio.src = blobUrl; else els.audio.removeAttribute("src");
  els.player.hidden = !blobUrl;
}

async function select(song) {
  current = song;
  els.formTitle.textContent = song ? song.title : "Новая песня";
  els.title.value = song ? song.title : "";
  els.item.value = song ? song.item : "";
  els.lyric.value = song ? song.lyric : "";
  els.stopAt.value = song && song.stop_at != null ? song.stop_at : "";
  els.huntSeconds.value = song ? song.hunt_seconds : 90;
  els.music.value = "";
  els.image.value = "";
  setPreview(null);
  els.btnDelete.hidden = !song;
  renderList();
  setAudio(null);
  if (song && song.has_image) {
    const res = await api(`/api/admin/songs/${encodeURIComponent(song.id)}/image`);
    setPreview(URL.createObjectURL(await res.blob()));
  }
  if (song && song.has_music) {
    const res = await api(`/api/admin/music/${encodeURIComponent(song.id)}`);
    setAudio(URL.createObjectURL(await res.blob()));
  }
}

// Выбранный файл можно прослушать и отметить остановку ещё до сохранения.
els.music.addEventListener("change", () => {
  const file = els.music.files[0];
  setAudio(file ? URL.createObjectURL(file) : null);
});

function setPreview(url) {
  if (els.imagePreview.src.startsWith("blob:")) URL.revokeObjectURL(els.imagePreview.src);
  if (url) els.imagePreview.src = url; else els.imagePreview.removeAttribute("src");
  els.imagePreview.hidden = !url;
}

els.image.addEventListener("change", () => {
  const file = els.image.files[0];
  setPreview(file ? URL.createObjectURL(file) : null);
});

els.btnMark.addEventListener("click", () => {
  els.stopAt.value = (Math.round(els.audio.currentTime * 10) / 10).toString();
  els.audio.pause();
});

els.btnTest.addEventListener("click", () => {
  const stop = Number(els.stopAt.value);
  if (!els.stopAt.value || Number.isNaN(stop)) { els.error.textContent = "Сначала отметь секунду остановки"; return; }
  testStop = stop;
  els.audio.currentTime = Math.max(0, stop - TEST_LEAD_S);
  els.audio.play();
});

els.audio.addEventListener("timeupdate", () => {
  if (testStop != null && els.audio.currentTime >= testStop) { els.audio.pause(); testStop = null; }
});

els.btnNew.addEventListener("click", () => run(() => select(null)));

els.form.addEventListener("submit", (e) => {
  e.preventDefault();
  run(async () => {
    const body = {
      title: els.title.value.trim(),
      item: els.item.value.trim(),
      lyric: els.lyric.value.trim(),
      stop_at: els.stopAt.value === "" ? null : Number(els.stopAt.value),
      hunt_seconds: Number(els.huntSeconds.value) || 90,
    };
    let song = current
      ? await api(`/api/admin/songs/${encodeURIComponent(current.id)}`, { method: "PUT", body })
      : await api("/api/admin/songs", { method: "POST", body });
    current = song; // если файл не загрузится, повторное сохранение не создаст дубль
    const file = els.music.files[0];
    if (file) {
      const form = new FormData();
      form.append("music", file);
      els.saved.textContent = "Загружаю файл…";
      song = await api(`/api/admin/songs/${encodeURIComponent(song.id)}/music`, { method: "PUT", form });
    }
    const image = els.image.files[0];
    if (image) {
      const form = new FormData();
      form.append("image", image);
      els.saved.textContent = "Загружаю фото…";
      song = await api(`/api/admin/songs/${encodeURIComponent(song.id)}/image`, { method: "PUT", form });
    }
    songs = await api("/api/admin/songs");
    await select(songs.find((s) => s.id === song.id) || null);
    els.saved.textContent = "Сохранено";
  });
});

els.btnDelete.addEventListener("click", async () => {
  if (!current) return;
  const yes = await confirmDialog({ title: `Удалить песню «${current.title}»?`, text: "Файл песни и фото предмета тоже удалятся.", ok: "Удалить", danger: true });
  if (!yes) return;
  run(async () => {
    await api(`/api/admin/songs/${encodeURIComponent(current.id)}`, { method: "DELETE" });
    songs = await api("/api/admin/songs");
    await select(null);
  });
});

adminGate(async () => {
  songs = await api("/api/admin/songs");
  await select(null);
});
