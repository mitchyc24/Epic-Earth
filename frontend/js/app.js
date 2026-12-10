// Epic Earth website: date picker, live WebGL player, downloads.

import { GlobeRenderer } from "./globe.js";
import { Day, TextureCache } from "./day.js";

const config = window.EPIC_EARTH_CONFIG || {};
const API = (config.apiBase || "").replace(/\/$/, "");      // render server; "" = no downloads
const NASA = (config.nasaBase || "/nasa").replace(/\/$/, ""); // relay to NASA's EPIC service
const SECONDS_PER_DAY_AT_1X = 60;
const POLL_MS = 3000;

const $ = (id) => document.getElementById(id);
const el = {
  date: $("date"), prev: $("prev"), next: $("next"), latest: $("latest"), note: $("date-note"),
  frame: $("frame"), canvas: $("globe"), video: $("video"), buffering: $("buffering"),
  overlay: $("overlay"), statusText: $("status-text"), statusDetail: $("status-detail"),
  barFill: $("bar-fill"), retry: $("retry"),
  transport: $("transport"), play: $("play"), scrub: $("scrub"), ticks: $("ticks"),
  clock: $("clock"), speed: $("speed"), hd: $("hd"), meta: $("meta"),
  downloads: $("downloads"), dlReady: $("dl-ready"), dlMake: $("dl-make"), dlMakeBtn: $("dl-make-btn"),
  dlStatus: $("dl-status"), dlVideo: $("dl-video"), dlVideoSize: $("dl-video-size"),
  dlGif: $("dl-gif"), dlGifSize: $("dl-gif-size"),
};

const HD_KEY = "epic-earth-hd";
let hd = false;
try { hd = localStorage.getItem(HD_KEY) === "1"; } catch (_) { /* storage blocked */ }

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

let renderer = null;
try { renderer = GlobeRenderer.create(el.canvas); } catch (err) { console.warn("WebGL unavailable:", err); }
const live = !!renderer;

let dates = [];
let dateSet = new Set();
let current = null;
let seq = 0;              // bumps on every day change; stale async work checks it

// ---- small helpers --------------------------------------------------------

function formatBytes(n) {
  if (n == null) return "";
  return n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
}

function formatLong(day) {
  return new Date(day + "T00:00:00Z").toLocaleDateString(undefined,
    { timeZone: "UTC", weekday: "long", year: "numeric", month: "long", day: "numeric" });
}

function hhmm(t) {
  const d = new Date(t);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")} UTC`;
}

function showStatus(text, detail = "", fraction = null, kind = "busy") {
  el.overlay.hidden = false;
  el.overlay.classList.toggle("error", kind === "error");
  el.overlay.classList.toggle("idle", fraction === null && kind !== "error");
  el.statusText.textContent = text;
  el.statusDetail.textContent = detail;
  el.barFill.style.width = `${Math.round((fraction || 0) * 100)}%`;
  el.retry.hidden = kind !== "error";
}

function hideStatus() { el.overlay.hidden = true; }

function errorMessage(err) {
  return err instanceof TypeError
    ? ["Can't reach NASA's photo service", "Check your connection, or try again in a moment."]
    : ["Something went wrong", err.message];
}

// ---- live player ----------------------------------------------------------

const player = {
  day: null,
  cache: null,
  t: 0,               // current moment, ms since epoch (UTC)
  playing: !reducedMotion,
  rate: 1,
  last: 0,            // previous animation timestamp
  dirty: true,
  started: false,     // first frame drawn
  scrubbing: false,

  load(day) {
    this.stop();
    this.day = day;
    if (this.cache) this.cache.clear();
    const size = renderer.resize();
    // Photos are 2048 px; a smaller canvas gets smaller textures.
    this.cache = new TextureCache(renderer, 4, size <= 1100 ? 1080 : 2048);
    this.t = day.start;
    this.started = false;
    this.dirty = true;
    drawTicks(day);
    this.updateButton();
    this.last = performance.now();
    this.raf = requestAnimationFrame((ts) => this.tick(ts));
  },

  stop() {
    cancelAnimationFrame(this.raf);
    this.day = null;
  },

  msPerSecond() {
    return ((this.day.end - this.day.start) / SECONDS_PER_DAY_AT_1X) * this.rate;
  },

  tick(ts) {
    const day = this.day;
    if (!day) return;
    const dt = Math.min(0.1, (ts - this.last) / 1000); // clamp after tab switches
    this.last = ts;

    const { k, a, b, w } = day.bracket(this.t);
    // Keep the photos needed now and next on the GPU.
    for (const p of [a, b, day.photos[k + 2]]) if (p) this.cache.ensure(p);
    const ta = this.cache.get(a), tb = this.cache.get(b);
    const ready = ta && tb;
    el.buffering.hidden = ready || !this.started || !this.playing;

    if (ready) {
      if (this.playing && !this.scrubbing && this.started) {
        this.t += dt * this.msPerSecond();
        if (this.t >= day.end) this.t = day.start + (this.t - day.end); // loop
        this.dirty = true;
      }
      const oldSize = renderer.canvas.width;
      if (renderer.resize() !== oldSize) this.dirty = true;
      if (this.dirty) {
        const cur = day.bracket(this.t);
        const ca = this.cache.get(cur.a), cb = this.cache.get(cur.b);
        if (ca && cb) {
          renderer.draw(day.viewAt(this.t), { ...cur.a, texture: ca }, { ...cur.b, texture: cb }, cur.w, day.meanRadius());
          this.dirty = false;
          if (!this.started) {
            this.started = true;
            hideStatus();
          }
          this.updateReadout();
        }
      }
    }
    this.raf = requestAnimationFrame((t) => this.tick(t));
  },

  updateReadout() {
    const day = this.day;
    const f = (this.t - day.start) / (day.end - day.start);
    if (!this.scrubbing) el.scrub.value = String(Math.round(f * 1000));
    el.clock.textContent = hhmm(this.t);
  },

  seekFraction(f) {
    const day = this.day;
    if (!day) return;
    this.t = day.start + Math.min(1, Math.max(0, f)) * (day.end - day.start);
    this.dirty = true;
    el.clock.textContent = hhmm(this.t);
  },

  toggle() {
    this.playing = !this.playing;
    this.updateButton();
  },

  updateButton() {
    el.play.classList.toggle("paused", !this.playing);
    el.play.setAttribute("aria-label", this.playing ? "Pause" : "Play");
  },
};

function drawTicks(day) {
  el.ticks.replaceChildren(...day.photos.map((p) => {
    const s = document.createElement("span");
    s.style.left = `${((p.time - day.start) / (day.end - day.start)) * 100}%`;
    return s;
  }));
}

async function loadLive(date, mySeq) {
  showStatus("Finding photos…", formatLong(date), null);
  const day = new Day(date, NASA, hd);
  const count = await day.loadMetadata();
  if (mySeq !== seq) return;
  if (count < 2) {
    showStatus("Not enough photos for this day", `NASA has ${count} photo${count === 1 ? "" : "s"} for ${date}. Try another day.`, null, "error");
    el.retry.hidden = true;
    return;
  }
  const label = `${count} ${hd ? "HD " : ""}photos from NASA`;
  el.meta.textContent = label;
  showStatus(`Loading photos… 0 of ${count}`, "", 0);
  day.onProgress = (n, total) => {
    if (mySeq !== seq) { day.aborted = true; return; }
    if (!player.started) showStatus(`Loading photos… ${n} of ${total}`, "", n / total);
    el.meta.textContent = n < total ? `Loading photos ${n} of ${total}` : label;
  };
  // Start playing as soon as the first two photos are in; the rest stream in.
  const loading = day.loadPhotos();
  await Promise.race([
    loading,
    new Promise((resolve) => {
      const check = () => (day.photos[0].ready && day.photos[1].ready) || mySeq !== seq ? resolve() : setTimeout(check, 50);
      check();
    }),
  ]);
  if (mySeq !== seq) { day.aborted = true; return; }
  player.load(day);
  try {
    await loading;
  } catch (err) {
    if (mySeq !== seq) return;
    // Playback can carry on with what loaded; say what's missing.
    el.meta.textContent = `${day.loadedCount} of ${count} photos loaded; some didn't arrive`;
    if (day.loadedCount < 2) throw err;
  }
}

// ---- server videos: downloads, and playback where WebGL is missing --------

const downloads = {
  timer: null,

  reset() {
    clearTimeout(this.timer);
    el.dlReady.hidden = true;
    el.dlMake.hidden = true;
    el.dlStatus.hidden = true;
    el.dlStatus.classList.remove("error");
    el.downloads.hidden = !API;
  },

  async check(date, mySeq) {
    if (!API) return null;
    try {
      const res = await fetch(`${API}/api/days/${date}`);
      if (mySeq !== seq) return null;
      if (!res.ok) throw new Error(`status ${res.status}`);
      const body = await res.json();
      this.show(body, date, mySeq);
      return body;
    } catch (err) {
      if (mySeq !== seq) return null;
      el.downloads.hidden = true; // no render server reachable: just hide downloads
      return null;
    }
  },

  async make(date, mySeq) {
    el.dlMake.hidden = true;
    this.status("Starting…");
    try {
      const res = await fetch(`${API}/api/days/${date}/render`, { method: "POST" });
      const body = await res.json().catch(() => ({}));
      if (mySeq !== seq) return;
      if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
      this.show(body, date, mySeq);
    } catch (err) {
      if (mySeq !== seq) return;
      this.status(err instanceof TypeError ? "Can't reach the video server right now." : err.message, true);
      el.dlMake.hidden = false;
    }
  },

  status(text, isError = false) {
    el.dlStatus.hidden = !text;
    el.dlStatus.textContent = text || "";
    el.dlStatus.classList.toggle("error", isError);
  },

  show(body, date, mySeq) {
    el.downloads.hidden = false;
    el.dlReady.hidden = body.status !== "done";
    el.dlMake.hidden = !(body.status === "not_started" || body.status === "failed");
    if (body.status === "done") {
      this.status("");
      el.dlVideo.href = body.video.url;
      el.dlVideoSize.textContent = `${body.video.size}px · ${formatBytes(body.video.bytes)}`;
      el.dlGif.href = body.gif.url;
      el.dlGifSize.textContent = `${body.gif.size}px · ${formatBytes(body.gif.bytes)}`;
      if (!live) playVideo(body);
      return;
    }
    if (body.status === "not_started") {
      this.status("");
      if (!live) this.make(date, mySeq); // no live player: the video is the only way to watch
      return;
    }
    if (body.status === "failed") {
      this.status(body.error || "The video couldn't be made.", true);
      if (!live) showStatus("This day couldn't be made", body.error || "", null, "error");
      return;
    }
    const pct = Math.round((body.progress || 0) * 100);
    const ahead = body.status === "queued" && body.queue_position > 0 ? ` (${body.queue_position} ahead)` : "";
    this.status(`Making the downloadable video… ${pct}%${ahead}. This takes a few minutes.`);
    if (!live) showStatus(`Making the video… ${pct}%`, "The first viewing of a day takes a few minutes.", body.progress || 0);
    this.timer = setTimeout(() => this.check(date, mySeq), POLL_MS);
  },
};

function playVideo(body) {
  el.video.hidden = false;
  el.canvas.hidden = true;
  el.video.src = body.web_video.url;
  el.video.controls = true;
  el.video.play().catch(() => {});
  el.video.addEventListener("playing", hideStatus, { once: true });
  el.video.addEventListener("canplay", hideStatus, { once: true });
  el.meta.textContent = body.image_count ? `${body.image_count} photos · ${body.frames.toLocaleString()} frames at ${body.fps} fps` : "";
}

// ---- choosing a day ---------------------------------------------------------

function nearestAvailable(day) {
  if (dateSet.has(day)) return day;
  const t = Date.parse(day);
  let best = dates[0];
  for (const d of dates) if (Math.abs(Date.parse(d) - t) < Math.abs(Date.parse(best) - t)) best = d;
  return best;
}

function updateNav() {
  const i = dates.indexOf(current);
  el.next.disabled = i <= 0;
  el.prev.disabled = i < 0 || i >= dates.length - 1;
  el.latest.disabled = current === dates[0];
}

function select(day, { push = true } = {}) {
  const chosen = nearestAvailable(day);
  const note = chosen !== day ? `NASA has no photos for ${day}; showing the nearest day, ${chosen}.` : "";
  el.note.textContent = note;
  el.note.hidden = !note;
  if (chosen === current) return;
  current = chosen;
  el.date.value = chosen;
  updateNav();
  const url = new URL(location.href);
  url.searchParams.set("date", chosen);
  history[push ? "pushState" : "replaceState"]({ date: chosen }, "", url);
  load(chosen);
}

async function load(date) {
  const mySeq = ++seq;
  downloads.reset();
  el.meta.textContent = "";
  el.clock.textContent = "--:-- UTC";
  if (live) {
    player.stop();
    downloads.check(date, mySeq);
    try {
      await loadLive(date, mySeq);
    } catch (err) {
      if (mySeq === seq) showStatus(...errorMessage(err), null, "error");
    }
  } else {
    el.video.pause();
    el.video.removeAttribute("src");
    showStatus("Checking…", formatLong(date), null);
    const body = await downloads.check(date, mySeq);
    if (mySeq === seq && !body) {
      showStatus("This browser can't run the live globe", "And the video server isn't reachable right now. Try again later or in another browser.", null, "error");
    }
  }
}

// ---- wiring -------------------------------------------------------------------

el.date.addEventListener("change", () => { if (el.date.value) select(el.date.value); });
el.prev.addEventListener("click", () => step(-1));
el.next.addEventListener("click", () => step(1));
el.latest.addEventListener("click", () => select(dates[0]));
el.retry.addEventListener("click", () => {
  if (!dates.length) return init();
  if (current) load(current);
});
el.dlMakeBtn.addEventListener("click", () => downloads.make(current, seq));
window.addEventListener("popstate", (e) => {
  const day = (e.state && e.state.date) || new URL(location.href).searchParams.get("date");
  if (day && dates.length) select(day, { push: false });
});

function step(delta) {
  const i = dates.indexOf(current);
  const j = i - delta; // dates are newest first
  if (i >= 0 && j >= 0 && j < dates.length) select(dates[j]);
}

if (live) {
  el.play.addEventListener("click", () => player.toggle());
  el.speed.addEventListener("change", () => { player.rate = Number(el.speed.value); });
  el.hd.checked = hd;
  el.hd.addEventListener("change", () => {
    hd = el.hd.checked;
    try { localStorage.setItem(HD_KEY, hd ? "1" : "0"); } catch (_) { /* storage blocked */ }
    if (current) load(current);
  });
  el.scrub.addEventListener("input", () => {
    player.scrubbing = true;
    player.seekFraction(Number(el.scrub.value) / 1000);
  });
  el.scrub.addEventListener("change", () => { player.scrubbing = false; });
  el.frame.addEventListener("click", (e) => { if (el.overlay.hidden && e.target === el.canvas) player.toggle(); });
  document.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (e.code === "Space" && !["input", "select", "button", "textarea", "a"].includes(tag)) {
      e.preventDefault();
      player.toggle();
    }
  });
  window.addEventListener("resize", () => { player.dirty = true; });
} else {
  el.transport.hidden = true;
}

async function init() {
  showStatus("Loading…", "", null);
  try {
    const res = await fetch(`${NASA}/api/natural/all`);
    if (!res.ok) throw new Error(`NASA's date list didn't load (${res.status})`);
    dates = (await res.json()).map((d) => d.date).sort().reverse();
    dateSet = new Set(dates);
    el.date.min = dates[dates.length - 1];
    el.date.max = dates[0];
    const wanted = new URL(location.href).searchParams.get("date");
    select(wanted && /^\d{4}-\d{2}-\d{2}$/.test(wanted) ? wanted : dates[0], { push: false });
  } catch (err) {
    showStatus(...errorMessage(err), null, "error");
  }
}

init();
