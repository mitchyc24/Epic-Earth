// Local development settings. On Netlify the build replaces this file
// (see netlify.toml).
window.EPIC_EARTH_CONFIG = {
  // Render server, for MP4/GIF downloads. Empty hides downloads.
  apiBase: "http://localhost:8000",
  // Relay to NASA's EPIC service. Netlify serves /nasa itself; locally the
  // backend provides the same relay.
  nasaBase: "http://localhost:8000/nasa",
};
