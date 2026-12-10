"use strict";

(() => {
  const API = (window.EPIC_EARTH_CONFIG && window.EPIC_EARTH_CONFIG.apiBase || "").replace(/\/$/, "");
  const POLL_MS = 2000;

  const $ = (id) => document.getElementById(id);
  const el = {
    date: $("date"), prev: $("prev"), next: $("next"), latest: $("latest"), note: $("date-note"),
    video: $("video"), overlay: $("overlay"), statusText: $("status-text"), statusDetail: $("status-detail"),
    barFill: $("bar-fill"), retry: $("retry"), clock: $("clock"), meta: $("meta"),
    downloads: $("downloads"), dlVideo: $("dl-video"), dlVideoSize: $("dl-video-size"),
    dlGif: $("dl-gif"), dlGifSize: $("dl-gif-size"),
  };

  let dates = [];          // available dates, newest first ("YYYY-MM-DD")
  let dateSet = new Set();
  let current = null;      // date being shown
  let pollTimer = null;
  let requestSeq = 0;      // ignore responses for dates the user has left
  let span = null;         // {start, end} of the day's photos, ms since epoch

  const STAGES = {
    queued: "Waiting in line",
    downloading: "Downloading NASA's photos",
    rendering: "Turning the globe",
    encoding: "Making the video",
  };

  async function api(path, options) {
    const res = await fetch(API + path, options);
    let body = null;
    try { body = await res.json(); } catch (_) { /* not JSON */ }
    if (!res.ok) {
      const err = new Error((body && body.detail) || `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return body;
  }

  function formatBytes(n) {
    if (!n && n !== 0) return "";
    return n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
  }

  function formatLong(day) {
    const d = new Date(day + "T00:00:00Z");
    return d.toLocaleDateString(undefined, { timeZone: "UTC", weekday: "long", year: "numeric", month: "long", day: "numeric" });
  }

  // ---- overlay states ----------------------------------------------------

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

  // ---- date handling -----------------------------------------------------

  function nearestAvailable(day) {
    if (dateSet.has(day)) return day;
    // dates is newest first; pick the closest by absolute distance.
    const t = Date.parse(day);
    let best = dates[0];
    for (const d of dates) {
      if (Math.abs(Date.parse(d) - t) < Math.abs(Date.parse(best) - t)) best = d;
    }
    return best;
  }

  function step(delta) {
    const i = dates.indexOf(current);
    if (i < 0) return;
    // newest first, so "next day" is a lower index
    const j = i - delta;
    if (j >= 0 && j < dates.length) select(dates[j]);
  }

  function updateNav() {
    const i = dates.indexOf(current);
    el.next.disabled = i <= 0;
    el.prev.disabled = i < 0 || i >= dates.length - 1;
    el.latest.disabled = current === dates[0];
  }

  function select(day, { push = true, note = "" } = {}) {
    const chosen = nearestAvailable(day);
    if (chosen !== day && !note) note = `NASA has no photos for ${day}; showing the nearest day, ${chosen}.`;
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

  // ---- loading a day -----------------------------------------------------

  function resetPlayer() {
    clearTimeout(pollTimer);
    el.video.pause();
    el.video.removeAttribute("src");
    el.video.load();
    el.downloads.hidden = true;
    el.clock.textContent = "--:-- UTC";
    el.meta.textContent = "";
    span = null;
  }

  async function load(day) {
    const seq = ++requestSeq;
    resetPlayer();
    showStatus("Checking…", formatLong(day), null);
    try {
      let body = await api(`/api/days/${day}`);
      if (seq !== requestSeq) return;
      if (body.status === "not_started" || body.status === "failed") {
        body = await api(`/api/days/${day}/render`, { method: "POST" });
        if (seq !== requestSeq) return;
      }
      handle(day, body, seq);
    } catch (err) {
      if (seq === requestSeq) showError(err);
    }
  }

  function handle(day, body, seq) {
    if (body.status === "done") return play(body);
    if (body.status === "failed") {
      return showStatus("This day couldn't be made", body.error || "Something went wrong.", null, "error");
    }
    const label = STAGES[body.status] || "Working";
    let detail = "The first viewing of a day takes a few minutes. After that it's instant for everyone.";
    if (body.status === "queued" && body.queue_position > 0) {
      detail = `${body.queue_position} other day${body.queue_position === 1 ? " is" : "s are"} being made first. ` + detail;
    }
    showStatus(`${label}… ${Math.round(body.progress * 100)}%`, detail, body.progress);
    pollTimer = setTimeout(async () => {
      try {
        const next = await api(`/api/days/${day}`);
        if (seq === requestSeq) handle(day, next, seq);
      } catch (err) {
        if (seq === requestSeq) showError(err);
      }
    }, POLL_MS);
  }

  function play(body) {
    showStatus("Loading video…", "", null);
    span = body.first_image_at && body.last_image_at
      ? { start: Date.parse(body.first_image_at), end: Date.parse(body.last_image_at) }
      : null;
    el.video.src = body.web_video.url;
    el.video.play().catch(() => { /* autoplay blocked: controls still work */ });
    el.video.controls = true;
    el.dlVideo.href = body.video.url;
    el.dlVideoSize.textContent = `${body.video.size}px · ${formatBytes(body.video.bytes)}`;
    el.dlGif.href = body.gif.url;
    el.dlGifSize.textContent = `${body.gif.size}px · ${formatBytes(body.gif.bytes)}`;
    el.downloads.hidden = false;
    el.meta.textContent = body.image_count
      ? `${body.image_count} photos · ${body.frames.toLocaleString()} frames at ${body.fps} fps`
      : "";
  }

  function showError(err) {
    const offline = !err.status;
    showStatus(
      offline ? "Can't reach the Epic Earth server" : "Something went wrong",
      offline ? "Check your connection, or try again in a moment." : err.message,
      null,
      "error",
    );
  }

  // ---- clock synced to playback -----------------------------------------

  function updateClock() {
    if (span && el.video.duration) {
      const t = span.start + (span.end - span.start) * (el.video.currentTime / el.video.duration);
      const d = new Date(t);
      el.clock.textContent = `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")} UTC`;
    }
  }

  // ---- wiring ------------------------------------------------------------

  el.video.addEventListener("playing", hideStatus);
  el.video.addEventListener("canplay", () => { if (el.video.paused) hideStatus(); });
  el.video.addEventListener("timeupdate", updateClock);
  el.video.addEventListener("error", () => {
    if (el.video.getAttribute("src")) showStatus("The video wouldn't play", "Try again, or download it below.", null, "error");
  });
  el.date.addEventListener("change", () => { if (el.date.value) select(el.date.value); });
  el.prev.addEventListener("click", () => step(-1));
  el.next.addEventListener("click", () => step(1));
  el.latest.addEventListener("click", () => select(dates[0]));
  el.retry.addEventListener("click", () => { if (current) load(current); else init(); });
  window.addEventListener("popstate", (e) => {
    const day = (e.state && e.state.date) || new URL(location.href).searchParams.get("date");
    if (day && dates.length) select(day, { push: false });
  });

  async function init() {
    showStatus("Loading…", "", null);
    try {
      const body = await api("/api/dates");
      dates = body.dates;
      dateSet = new Set(dates);
      el.date.min = body.earliest;
      el.date.max = body.latest;
      const wanted = new URL(location.href).searchParams.get("date");
      const valid = wanted && /^\d{4}-\d{2}-\d{2}$/.test(wanted) ? wanted : dates[0];
      select(valid, { push: false });
    } catch (err) {
      showError(err);
    }
  }

  init();
})();
