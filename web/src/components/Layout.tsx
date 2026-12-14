import { Link, NavLink, Outlet } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useAuthMode } from "../api/hooks";
import { logout } from "../api/client";
import { useTheme } from "../theme";
import { MoonIcon, PulseIcon, SunIcon } from "./Icons";
import "../pages/LoginPage.css";

export function Layout() {
  const { theme, toggleTheme } = useTheme();
  const nextThemeLabel = theme === "dark" ? "Light" : "Dark";
  const { data: healthz } = useAuthMode();
  const authMode = healthz?.auth;
  const queryClient = useQueryClient();

  async function onLogout() {
    await logout();
    // Drop cached fleet data so a logged-out user sees nothing from the session.
    queryClient.clear();
    window.location.hash = "#/login";
  }

  return (
    <div className="shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>

      <header className="topbar">
        <div className="topbar-inner">
          <div className="topbar-left">
            <Link to="/" className="brand">
              <span className="brand-mark">
                <PulseIcon />
              </span>
              <span>Jobbeat</span>
            </Link>

            <nav className="nav" aria-label="Primary">
              <NavLink to="/" end className="nav-link">
                Fleet
              </NavLink>
              <NavLink to="/add-host" className="nav-link">
                Add a host
              </NavLink>
            </nav>
          </div>

          <div className="topbar-right">
            {authMode === "locked" && (
              <button
                type="button"
                className="theme-toggle"
                onClick={() => void onLogout()}
              >
                <span>Log out</span>
              </button>
            )}
            <button
              type="button"
              className="theme-toggle"
              onClick={toggleTheme}
              aria-label={`Switch to ${nextThemeLabel.toLowerCase()} theme`}
              aria-pressed={theme === "light"}
            >
              {theme === "dark" ? <SunIcon /> : <MoonIcon />}
              <span>{nextThemeLabel}</span>
            </button>
          </div>
        </div>
      </header>

      <main id="main-content" className="main-container">
        {authMode === "open" && (
          <p className="auth-banner" role="status">
            Unauthenticated mode — the dashboard is open to the network.
            Set JOBBEAT_ADMIN_PASSWORD on the server to require a login.
          </p>
        )}
        <Outlet />
      </main>
    </div>
  );
}
