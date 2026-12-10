// Loads one day of EPIC photos for the live player.
//
// Photos are fetched through our own /nasa/ relay (NASA's image server does
// not allow cross-site pixel access): 1080 px JPGs of about 200 KB each, or
// in HD mode the full 2048 px PNGs of about 3 MB each.
// Only the compressed files are kept; a few photos at a time are decoded and
// uploaded to the GPU, so memory stays small even on phones.

const DETECT_SIZE = 512;
const THRESHOLD = 24;

/** Make longitudes continuous across the dateline. */
export function unwrapLongitudes(lons) {
  const out = [lons[0]];
  for (let i = 1; i < lons.length; i++) {
    let d = lons[i] - lons[i - 1];
    d -= 360 * Math.round(d / 360);
    out.push(out[i - 1] + d);
  }
  return out;
}

/** Find the Earth's disk (centre and radius as fractions of the image size). */
export function detectDisk(bitmap) {
  const canvas = typeof OffscreenCanvas !== "undefined"
    ? new OffscreenCanvas(DETECT_SIZE, DETECT_SIZE)
    : Object.assign(document.createElement("canvas"), { width: DETECT_SIZE, height: DETECT_SIZE });
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(bitmap, 0, 0, DETECT_SIZE, DETECT_SIZE);
  const px = ctx.getImageData(0, 0, DETECT_SIZE, DETECT_SIZE).data;
  let n = 0, sx = 0, sy = 0;
  for (let y = 0, i = 0; y < DETECT_SIZE; y++) {
    for (let x = 0; x < DETECT_SIZE; x++, i += 4) {
      const g = 0.299 * px[i] + 0.587 * px[i + 1] + 0.114 * px[i + 2];
      if (g > THRESHOLD) { n++; sx += x; sy += y; }
    }
  }
  if (n < 500) throw new Error("no Earth disk found in photo");
  // +0.5: pixel centres
  return {
    cx: (sx / n + 0.5) / DETECT_SIZE,
    cy: (sy / n + 0.5) / DETECT_SIZE,
    r: Math.sqrt(n / Math.PI) / DETECT_SIZE,
  };
}

function parseUtc(s) {
  // "2024-06-01 00:41:06" is UTC
  return Date.parse(s.replace(" ", "T") + "Z");
}

export class Day {
  constructor(date, nasaBase, hd = false) {
    this.date = date;
    this.hd = hd;
    this.nasaBase = nasaBase.replace(/\/$/, "");
    this.photos = [];      // {image, time, lat, lon, blob, disk, ready}
    this.onProgress = () => {};
    this.aborted = false;
  }

  get start() { return this.photos[0].time; }
  get end() { return this.photos[this.photos.length - 1].time; }
  get loadedCount() { return this.photos.filter((p) => p.ready).length; }

  async loadMetadata() {
    const res = await fetch(`${this.nasaBase}/api/natural/date/${this.date}`);
    if (!res.ok) throw new Error(`NASA's photo list didn't load (${res.status})`);
    const items = await res.json();
    items.sort((a, b) => parseUtc(a.date) - parseUtc(b.date));
    const lons = unwrapLongitudes(items.map((i) => i.centroid_coordinates.lon));
    this.photos = items.map((item, k) => ({
      image: item.image,
      time: parseUtc(item.date),
      lat: item.centroid_coordinates.lat,
      lon: lons[k],
      blob: null,
      disk: null,
      ready: false,
    }));
    return this.photos.length;
  }

  photoUrl(p) {
    const d = new Date(p.time);
    const ymd = `${d.getUTCFullYear()}/${String(d.getUTCMonth() + 1).padStart(2, "0")}/${String(d.getUTCDate()).padStart(2, "0")}`;
    const ext = this.hd ? "png" : "jpg";
    return `${this.nasaBase}/archive/natural/${ymd}/${ext}/${p.image}.${ext}`;
  }

  /** Download every photo, in time order, a few at a time. */
  async loadPhotos(concurrency = 4) {
    let next = 0;
    const worker = async () => {
      while (!this.aborted && next < this.photos.length) {
        const p = this.photos[next++];
        await this.loadPhoto(p);
        this.onProgress(this.loadedCount, this.photos.length);
      }
    };
    await Promise.all(Array.from({ length: concurrency }, worker));
  }

  async loadPhoto(p, attempts = 3) {
    for (let i = 0; ; i++) {
      try {
        const res = await fetch(this.photoUrl(p));
        if (!res.ok) throw new Error(`photo ${p.image} didn't load (${res.status})`);
        p.blob = await res.blob();
        const bmp = await createImageBitmap(p.blob);
        p.disk = detectDisk(bmp);
        bmp.close();
        p.ready = true;
        return;
      } catch (err) {
        if (i + 1 >= attempts || this.aborted) throw err;
        await new Promise((r) => setTimeout(r, 1000 * 2 ** i));
      }
    }
  }

  /** The two photos around time t, and how far t is from the first to the second. */
  bracket(t) {
    const ps = this.photos;
    let k = 0;
    while (k < ps.length - 2 && ps[k + 1].time <= t) k++;
    const a = ps[k], b = ps[k + 1];
    const span = b.time - a.time;
    const w = span > 0 ? Math.min(1, Math.max(0, (t - a.time) / span)) : 0;
    return { k, a, b, w };
  }

  /** Viewpoint at time t: the satellite's sub-point, interpolated. */
  viewAt(t) {
    const { a, b, w } = this.bracket(t);
    return { lat: a.lat + (b.lat - a.lat) * w, lon: a.lon + (b.lon - a.lon) * w };
  }

  meanRadius() {
    const ds = this.photos.filter((p) => p.disk).map((p) => p.disk.r);
    return ds.reduce((s, r) => s + r, 0) / ds.length;
  }
}

/** Keeps a handful of photos decoded on the GPU, least recently used out first. */
export class TextureCache {
  constructor(renderer, capacity = 4, maxSize = 2048) {
    this.renderer = renderer;
    this.capacity = capacity;
    this.maxSize = maxSize;
    this.entries = new Map(); // photo -> {texture, used}
    this.pending = new Map(); // photo -> Promise
    this.clock = 0;
  }

  get(photo) {
    const e = this.entries.get(photo);
    if (e) e.used = ++this.clock;
    return e ? e.texture : null;
  }

  /** Start decoding a photo onto the GPU if it isn't there yet. */
  ensure(photo) {
    if (!photo.ready || this.entries.has(photo) || this.pending.has(photo)) return;
    const size = this.maxSize;
    // Shrink big photos for small canvases; mipmaps handle the rest.
    const job = createImageBitmap(photo.blob)
      .then((bmp) => {
        if (bmp.width <= size) return bmp;
        bmp.close();
        return createImageBitmap(photo.blob, { resizeWidth: size, resizeHeight: size, resizeQuality: "high" });
      })
      .then((bmp) => {
        this.pending.delete(photo);
        if (this.disposed) { bmp.close(); return; }
        const texture = this.renderer.createTexture(bmp);
        bmp.close();
        this.entries.set(photo, { texture, used: ++this.clock });
        this.evict();
      })
      .catch(() => this.pending.delete(photo));
    this.pending.set(photo, job);
  }

  evict() {
    while (this.entries.size > this.capacity) {
      let oldest = null;
      for (const [photo, e] of this.entries) if (!oldest || e.used < oldest[1].used) oldest = [photo, e];
      this.renderer.deleteTexture(oldest[1].texture);
      this.entries.delete(oldest[0]);
    }
  }

  clear() {
    this.disposed = true;
    for (const e of this.entries.values()) this.renderer.deleteTexture(e.texture);
    this.entries.clear();
    this.pending.clear();
  }
}
