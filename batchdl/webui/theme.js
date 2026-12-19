// Apply the saved theme before the page is drawn, so it doesn't flash the wrong colors.
// app.js keeps this cache in step with the settings stored by the daemon.
try {
  const t = JSON.parse(localStorage.getItem("batchdl.theme") || "{}");
  if (t.theme === "light" || t.theme === "dark") document.documentElement.dataset.theme = t.theme;
  if (t.accent && t.accent !== "cyan") document.documentElement.dataset.accent = t.accent;
} catch (e) { /* no storage: the default theme is fine */ }
