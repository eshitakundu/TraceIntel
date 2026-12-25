import { useEffect } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

import { useHealth } from "../hooks/useHealth";

const titles: Record<string, string> = {
  check: "Pre-sign check",
  methodology: "Methodology",
  architecture: "Architecture",
  reports: "Transaction report",
  analysis: "Analysis",
  demo: "Recorded analysis",
};

export default function Layout() {
  const readiness = useHealth();
  const { pathname } = useLocation();
  useEffect(() => {
    const section = pathname.split("/")[1];
    document.title = section
      ? (titles[section] ?? "Page not found") + " | TraceIntel"
      : "TraceIntel | Pre-sign check for AI agents with wallets";
    const target = document.getElementById(window.location.hash.slice(1));
    if (target) target.scrollIntoView();
    else window.scrollTo({ top: 0, left: 0, behavior: "auto" });
  }, [pathname]);
  return (
    <div className="app">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <div className="ambient" aria-hidden="true">
        <span className="orb orb-warm" />
        <span className="orb orb-cool" />
      </div>
      <header className="site-header">
        <Link className="brand" to="/" translate="no">
          <span className="brand-key keycap">
            <img
              className="brand-mark"
              src="/traceintel-mark.svg"
              alt=""
              width="20"
              height="20"
            />
          </span>
          TRACEINTEL
        </Link>
        <nav aria-label="Main navigation">
          <NavLink to="/check" aria-label="Pre-sign check">
            Pre-sign<span className="nav-extra"> check</span>
          </NavLink>
          <NavLink to="/methodology">Methodology</NavLink>
          <NavLink to="/architecture">Architecture</NavLink>
          <a href="/docs">API docs</a>
        </nav>
      </header>
      <main id="main-content">
        <div className="page" key={pathname}>
          <Outlet context={readiness} />
        </div>
      </main>
      <footer className="site-footer">
        <div className="footer-brand">
          <strong translate="no">TraceIntel</strong>
          <p>
            A read-only pre-sign check for AI agents that hold wallets, and
            forensics for old approvals.
          </p>
        </div>
        <p className="footer-credit">
          Designed and built by{" "}
          <a
            href="https://github.com/eshitakundu"
            target="_blank"
            rel="noreferrer"
          >
            Eshita Kundu
          </a>
        </p>
        <nav aria-label="Footer">
          <a
            href="https://github.com/eshitakundu/TraceIntel"
            target="_blank"
            rel="noreferrer"
          >
            Source ↗
          </a>
        </nav>
      </footer>
    </div>
  );
}
