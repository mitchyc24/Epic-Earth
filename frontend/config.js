// Where the site finds its services. Running on this machine, it uses the
// local backend for both; anywhere else it uses the /nasa relay that
// netlify.toml sets up, and no render server (downloads hidden).
// A Netlify build with EPIC_API_BASE set replaces this file to turn
// downloads on (see netlify.toml).
(() => {
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  window.EPIC_EARTH_CONFIG = local
    ? { apiBase: "http://localhost:8000", nasaBase: "http://localhost:8000/nasa" }
    : { apiBase: "", nasaBase: "/nasa" };
})();
