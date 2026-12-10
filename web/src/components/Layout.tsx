import { Link, NavLink, Outlet } from "react-router-dom";
import { useTheme } from "../theme";
import { MoonIcon, PulseIcon, SunIcon } from "./Icons";

export function Layout() {
  const { theme, toggleTheme } = useTheme();
  const nextThemeLabel = theme === "dark" ? "Light" : "Dark";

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
            </nav>
          </div>

          <div className="topbar-right">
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
        <Outlet />
      </main>
    </div>
  );
}
