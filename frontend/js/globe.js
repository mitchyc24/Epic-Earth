// WebGL2 renderer: draws the Earth at any moment between two EPIC photos.
//
// The same method as the server (backend/epic_earth/geometry.py): each
// output pixel is traced to a point on the globe, that point is looked up in
// the two nearest photos, and the samples are blended by time and by how
// face-on each photo sees the point. Runs per pixel on the GPU, so it keeps
// up with the display's refresh rate even on phones.

const VERT = `#version 300 es
in vec2 a_pos;
void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }`;

const FRAG = `#version 300 es
precision highp float;

uniform vec2 u_canvas;        // canvas size, px
uniform float u_radius;       // Earth's radius on the canvas, px
// Rows of the matrix taking view screen coords to each photo's screen coords.
uniform vec3 u_a0, u_a1, u_b0, u_b1;
uniform vec3 u_diskA, u_diskB; // photo disk centre and radius, as fractions of the photo size
uniform float u_wB;            // time weight of photo B (A gets 1 - u_wB)
uniform sampler2D u_texA, u_texB;

out vec4 outColor;

vec4 sampleFrom(sampler2D tex, vec3 r0, vec3 r1, vec3 disk, vec3 p, float tw) {
  float sx = dot(r0, p);
  float sy = dot(r1, p);
  // The photo's forward axis is orthogonal to both rows.
  float sz = dot(cross(r0, r1), p);
  vec2 uv = vec2(disk.x + sx * disk.z, disk.y - sy * disk.z);
  float limb = smoothstep(0.0, 0.25, sz);
  float w = tw * limb;
  return vec4(texture(tex, uv).rgb * w, w);
}

void main() {
  vec2 c = (gl_FragCoord.xy - 0.5 * u_canvas) / u_radius;
  float rho = length(c);
  float alpha = clamp((1.0 - rho) * u_radius + 0.5, 0.0, 1.0);
  if (alpha <= 0.0) { outColor = vec4(0.0, 0.0, 0.0, 1.0); return; }
  vec2 xy = rho > 1.0 ? c / rho : c;  // anti-aliased rim maps to the limb
  vec3 p = vec3(xy, sqrt(max(0.0, 1.0 - dot(xy, xy))));

  vec4 a = sampleFrom(u_texA, u_a0, u_a1, u_diskA, p, 1.0 - u_wB);
  vec4 b = sampleFrom(u_texB, u_b0, u_b1, u_diskB, p, u_wB);
  float wsum = a.a + b.a;
  vec3 color = wsum > 1e-5 ? (a.rgb + b.rgb) / wsum : vec3(0.0);
  outColor = vec4(color * alpha, 1.0);
}`;

const RAD = Math.PI / 180;

/** Rows: east, north, forward unit vectors of a view centred on (lat, lon). */
export function viewBasis(latDeg, lonDeg) {
  const la = latDeg * RAD, lo = lonDeg * RAD;
  const sl = Math.sin(la), cl = Math.cos(la), so = Math.sin(lo), co = Math.cos(lo);
  return [
    [-so, co, 0],
    [-sl * co, -sl * so, cl],
    [cl * co, cl * so, sl],
  ];
}

/** First two rows of the matrix taking `view` screen coords to `src` screen coords. */
export function viewToView(view, src) {
  // M = B_src * B_view^T, so M[i][j] = dot(src[i], view[j])
  const dot = (u, v) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
  return [0, 1].map((i) => [0, 1, 2].map((j) => dot(src[i], view[j])));
}

function compile(gl, type, source) {
  const sh = gl.createShader(type);
  gl.shaderSource(sh, source);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    throw new Error("shader: " + gl.getShaderInfoLog(sh));
  }
  return sh;
}

export class GlobeRenderer {
  /** Returns null if the browser has no WebGL2. */
  static create(canvas) {
    const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, preserveDrawingBuffer: false });
    return gl ? new GlobeRenderer(canvas, gl) : null;
  }

  constructor(canvas, gl) {
    this.canvas = canvas;
    this.gl = gl;
    const prog = gl.createProgram();
    gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VERT));
    gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FRAG));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error("link: " + gl.getProgramInfoLog(prog));
    this.prog = prog;
    gl.useProgram(prog);

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "a_pos");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

    this.u = {};
    for (const name of ["u_canvas", "u_radius", "u_a0", "u_a1", "u_b0", "u_b1", "u_diskA", "u_diskB", "u_wB", "u_texA", "u_texB"]) {
      this.u[name] = gl.getUniformLocation(prog, name);
    }
    gl.uniform1i(this.u.u_texA, 0);
    gl.uniform1i(this.u.u_texB, 1);
    this.maxTextureSize = gl.getParameter(gl.MAX_TEXTURE_SIZE);
  }

  /** Upload a decoded photo; returns a texture handle. */
  createTexture(bitmap) {
    const gl = this.gl;
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, bitmap);
    gl.generateMipmap(gl.TEXTURE_2D);  // smooth when the canvas is smaller than the photo
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return tex;
  }

  deleteTexture(tex) {
    this.gl.deleteTexture(tex);
  }

  /** Match the drawing buffer to the canvas's on-screen size. Returns its size. */
  resize(maxSize = 2048) {
    const dpr = window.devicePixelRatio || 1;
    const css = this.canvas.clientWidth || 512;
    const size = Math.max(64, Math.min(maxSize, this.maxTextureSize, Math.round(css * dpr)));
    if (this.canvas.width !== size || this.canvas.height !== size) {
      this.canvas.width = size;
      this.canvas.height = size;
    }
    return size;
  }

  /**
   * Draw one frame.
   * view: {lat, lon}; a, b: {lat, lon, disk: {cx, cy, r} (fractions of photo size), texture};
   * wB: 0..1 weight of b; radiusFraction: Earth radius as a fraction of the canvas size.
   */
  draw(view, a, b, wB, radiusFraction) {
    const gl = this.gl;
    const size = this.canvas.width;
    gl.viewport(0, 0, size, size);
    gl.useProgram(this.prog);
    const vb = viewBasis(view.lat, view.lon);
    const ma = viewToView(vb, viewBasis(a.lat, a.lon));
    const mb = viewToView(vb, viewBasis(b.lat, b.lon));
    gl.uniform2f(this.u.u_canvas, size, size);
    gl.uniform1f(this.u.u_radius, radiusFraction * size);
    gl.uniform3fv(this.u.u_a0, ma[0]);
    gl.uniform3fv(this.u.u_a1, ma[1]);
    gl.uniform3fv(this.u.u_b0, mb[0]);
    gl.uniform3fv(this.u.u_b1, mb[1]);
    gl.uniform3f(this.u.u_diskA, a.disk.cx, a.disk.cy, a.disk.r);
    gl.uniform3f(this.u.u_diskB, b.disk.cx, b.disk.cy, b.disk.r);
    gl.uniform1f(this.u.u_wB, wB);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, a.texture);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, b.texture);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
}
