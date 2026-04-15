const PARTY = window.PARTY_DATA;

const els = {
  roomCode: document.getElementById("roomCode"),
  addSongForm: document.getElementById("addSongForm"),
  filePath: document.getElementById("filePath"),
  title: document.getElementById("title"),
  artist: document.getElementById("artist"),
  queueList: document.getElementById("queueList"),
  currentSong: document.getElementById("currentSong"),
  status: document.getElementById("status"),
  audio: document.getElementById("audioPlayer"),
  nextBtn: document.getElementById("nextBtn"),
  togglePlayBtn: document.getElementById("togglePlayBtn"),
  uploadForm: document.getElementById("uploadForm"),
  audioFile: document.getElementById("audioFile"),
  jamendoForm: document.getElementById("jamendoForm"),
  jamendoQuery: document.getElementById("jamendoQuery"),
  jamendoResults: document.getElementById("jamendoResults"),
};

let state = PARTY.state;
let lastLoadedFile = null;
let jamendoTracks = [];

const socket = io();
socket.on("connect", () => {
  socket.emit("join_room", { room_code: PARTY.roomCode });
});

socket.on("room_state", (newState) => {
  state = newState;
  renderAll();
});

socket.on("library_updated", (payload) => {
  if (payload?.tracks) {
    renderTrackOptions(payload.tracks);
  }
});

function setStatus(text) {
  if (!els.status) return;
  els.status.textContent = text || "";
  if (!text) return;
  setTimeout(() => {
    if (els.status.textContent === text) {
      els.status.textContent = "";
    }
  }, 3500);
}

function renderAll() {
  renderCurrent();
  renderQueue();
}

function renderTrackOptions(tracks) {
  if (!els.filePath) return;
  const current = els.filePath.value;
  els.filePath.innerHTML = "";

  const first = document.createElement("option");
  first.value = "";
  first.textContent = tracks.length ? "Choisir un titre..." : "Aucune musique disponible";
  els.filePath.appendChild(first);

  for (const t of tracks) {
    const opt = document.createElement("option");
    opt.value = t.file_path;
    opt.textContent = `${t.artist} - ${t.title}`;
    els.filePath.appendChild(opt);
  }
  if (current && tracks.some((t) => t.file_path === current)) {
    els.filePath.value = current;
  }
}

function renderCurrent() {
  const current = state.current_song;
  if (!current) {
    els.currentSong.textContent = "Aucune musique en cours";
    els.audio.removeAttribute("src");
    els.audio.load();
    lastLoadedFile = null;
    return;
  }

  els.currentSong.textContent = `${current.artist} - ${current.title} (ajouté par ${current.added_by})`;
  const src = current.source === "jamendo"
    ? current.stream_url
    : `/media/${encodeURIComponent(current.file_path)}`;
  const currentKey = current.source === "jamendo" ? `jamendo:${current.stream_url}` : `local:${current.file_path}`;
  if (lastLoadedFile !== currentKey) {
    els.audio.src = src;
    els.audio.load();
    if (state.room.is_playing) {
      void els.audio.play().catch(() => {});
    }
    lastLoadedFile = currentKey;
  } else if (state.room.is_playing && els.audio.paused) {
    void els.audio.play().catch(() => {});
  } else if (!state.room.is_playing && !els.audio.paused) {
    els.audio.pause();
  }
}

function renderQueue() {
  els.queueList.innerHTML = "";
  for (const song of state.queue) {
    const li = document.createElement("li");
    li.className = "song";

    const text = document.createElement("div");
    text.className = "song-text";
    text.textContent = `${song.artist} - ${song.title} (par ${song.added_by})`;

    const voteBtn = document.createElement("button");
    voteBtn.className = `btn vote-btn ${song.viewer_voted ? "primary" : ""}`;
    voteBtn.textContent = `Vote (${song.votes})`;
    voteBtn.addEventListener("click", () => handleVote(song.id));

    li.appendChild(text);
    li.appendChild(voteBtn);
    els.queueList.appendChild(li);
  }
}

async function apiPost(url, data) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const payload = await res.json().catch(() => ({}));
  if (!res.ok || payload.ok === false) {
    throw new Error(payload.error || "Erreur serveur");
  }
  return payload;
}

async function handleVote(songId) {
  try {
    await apiPost("/vote", { room_code: PARTY.roomCode, song_id: songId });
  } catch (err) {
    setStatus(err.message);
  }
}

els.addSongForm?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const filePath = els.filePath.value.trim();
  if (!filePath) return;
  try {
    await apiPost("/add_song", {
      room_code: PARTY.roomCode,
      file_path: filePath,
      title: els.title.value.trim(),
      artist: els.artist.value.trim(),
    });
    els.title.value = "";
    els.artist.value = "";
    els.filePath.value = "";
    setStatus("Musique ajoutée.");
  } catch (err) {
    setStatus(err.message);
  }
});

els.uploadForm?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = els.audioFile?.files?.[0];
  if (!file) return;
  const formData = new FormData();
  formData.append("room_code", PARTY.roomCode);
  formData.append("audio_file", file);
  try {
    const res = await fetch("/upload_track", { method: "POST", body: formData });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok || payload.ok === false) throw new Error(payload.error || "Upload impossible");
    await loadLibrary();
    els.audioFile.value = "";
    setStatus("Fichier importé.");
  } catch (err) {
    setStatus(err.message);
  }
});

els.nextBtn?.addEventListener("click", async () => {
  try {
    await apiPost("/next_song", { room_code: PARTY.roomCode });
  } catch (err) {
    setStatus(err.message);
  }
});

els.togglePlayBtn?.addEventListener("click", async () => {
  try {
    const payload = await apiPost("/toggle_play", { room_code: PARTY.roomCode });
    setStatus(payload.is_playing ? "Lecture relancée." : "Lecture en pause.");
  } catch (err) {
    setStatus(err.message);
  }
});

els.audio?.addEventListener("ended", async () => {
  if (!PARTY.isAdmin) return;
  try {
    await apiPost("/next_song", { room_code: PARTY.roomCode });
  } catch {
    // Ignore; state will refresh via socket when possible.
  }
});

async function loadLibrary() {
  try {
    const res = await fetch(`/api/library/${encodeURIComponent(PARTY.roomCode)}`);
    const payload = await res.json().catch(() => ({}));
    if (!res.ok || payload.ok === false) return;
    renderTrackOptions(payload.tracks || []);
  } catch {
    // ignore
  }
}

function renderJamendoResults() {
  if (!els.jamendoResults) return;
  els.jamendoResults.innerHTML = "";
  for (const t of jamendoTracks) {
    const li = document.createElement("li");
    li.className = "song";
    const txt = document.createElement("div");
    txt.className = "song-text";
    txt.textContent = `${t.artist} - ${t.title}`;
    const btn = document.createElement("button");
    btn.className = "btn";
    btn.textContent = "Ajouter";
    btn.addEventListener("click", async () => {
      try {
        await apiPost("/add_online_song", {
          room_code: PARTY.roomCode,
          source: "jamendo",
          external_id: t.external_id,
          title: t.title,
          artist: t.artist,
          stream_url: t.stream_url,
        });
        setStatus("Musique Jamendo ajoutée.");
      } catch (err) {
        setStatus(err.message);
      }
    });
    li.appendChild(txt);
    li.appendChild(btn);
    els.jamendoResults.appendChild(li);
  }
}

els.jamendoForm?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = els.jamendoQuery.value.trim();
  if (!q) return;
  try {
    const res = await fetch(`/api/jamendo/search?q=${encodeURIComponent(q)}`);
    const payload = await res.json().catch(() => ({}));
    if (!res.ok || payload.ok === false) throw new Error(payload.error || "Recherche impossible");
    jamendoTracks = payload.tracks || [];
    renderJamendoResults();
    if (!jamendoTracks.length) setStatus("Aucun résultat Jamendo.");
  } catch (err) {
    setStatus(err.message);
  }
});

void loadLibrary();
renderAll();
