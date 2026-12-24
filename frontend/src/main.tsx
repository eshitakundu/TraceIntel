import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import "@fontsource-variable/atkinson-hyperlegible-next";
import "@fontsource/martian-mono/latin-400.css";
import "@fontsource/martian-mono/latin-600.css";
import App from "./App";
import "./styles.css";
import "./landing.css";
import "./pages.css";
import "./report.css";
import "./finish.css";
import "./presign.css";

// A deploy replaces the hashed files a tab opened earlier still asks for. The age check
// stops a reload loop when a file is really missing.
window.addEventListener("vite:preloadError", () => {
  if (performance.now() > 10_000) window.location.reload();
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>,
);
