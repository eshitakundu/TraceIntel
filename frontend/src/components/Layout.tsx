import { useEffect, type MouseEvent } from "react";
import { flushSync } from "react-dom";
import {
  Link,
  NavLink,
  Outlet,
  useLocation,
  useNavigate,
} from "react-router-dom";

import { useHealth } from "../hooks/useHealth";

const titles: Record<string, string> = {
  check: "Pre-sign check",
  methodology: "Methodology",
  architecture: "Architecture",
  docs: "API docs",
  reports: "Transaction report",
  analysis: "Analysis",
  demo: "Recorded analysis",
};

export default function Layout() {
  const readiness = useHealth();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  // Every page change is wiped over the old page (look.css).
  function turnPage(event: MouseEvent) {
    const link = (event.target as Element).closest("a");
    if (
      !link ||
      link.target ||
      event.button ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      link.origin !== window.location.origin ||
      /^\/(api\/|openapi)/.test(link.pathname) // served by the API, not by this app
    )
      return;
    if (link.pathname === window.location.pathname) {
      if (!link.hash) window.scrollTo({ top: 0 });
      return;
    }
    if (!document.startViewTransition) return;
    event.preventDefault();
    const to = link.pathname + link.search + link.hash;
    const turn = document.startViewTransition(() => {
      flushSync(() => navigate(to));
      // The next Tab starts on the new page, not at the old link.
      document.getElementById("main-content")?.focus({ preventScroll: true });
    });
    // A second click skips the first turn, which is fine.
    turn.ready.catch(() => undefined);
  }
  useEffect(() => {
    const section = pathname.split("/")[1];
    document.title = section
      ? (titles[section] ?? "Page not found") + " | TraceIntel"
      : "TraceIntel | Pre-sign check for AI agents with wallets";
    const target = document.getElementById(window.location.hash.slice(1));
    if (target) target.scrollIntoView();
    else window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  }, [pathname]);
  return (
    <div className="app" onClickCapture={turnPage}>
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="site-header">
        <Link className="brand" to="/" translate="no">
          <img
            className="brand-mark"
            src="/traceintel-mark.svg"
            alt=""
            width="32"
            height="22"
          />
          TraceIntel
        </Link>
        <nav aria-label="Main navigation">
          <NavLink to="/check" aria-label="Pre-sign check">
            Pre-sign<span className="nav-extra"> check</span>
          </NavLink>
          <NavLink to="/methodology">Methodology</NavLink>
          <NavLink to="/architecture">Architecture</NavLink>
          <NavLink to="/docs">API docs</NavLink>
        </nav>
      </header>
      <main id="main-content" tabIndex={-1}>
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
          <Link to="/methodology">Methodology</Link>
          <Link to="/architecture">Architecture</Link>
          <Link to="/docs">API docs</Link>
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
