import { HashRouter, Link, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { FleetPage } from "./pages/FleetPage";
import { JobDetailPage } from "./pages/JobDetailPage";
import { LoginPage } from "./pages/LoginPage";
import { AddHostPage } from "./pages/AddHostPage";
import { useDocumentTitle } from "./utils/useDocumentTitle";

function NotFoundPage() {
  useDocumentTitle("Page not found");
  return (
    <div className="panel panel-body" style={{ display: "grid", gap: "0.75rem", maxWidth: "460px" }}>
      <h1 style={{ fontSize: "1.125rem", fontWeight: 650 }}>Page not found</h1>
      <p style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
        The requested route does not exist.
      </p>
      <div>
        <Link to="/" className="nav-link" style={{ borderColor: "var(--border)" }}>
          Return to fleet
        </Link>
      </div>
    </div>
  );
}

export function App() {
  return (
    <HashRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<FleetPage />} />
          <Route path="/add-host" element={<AddHostPage />} />
          <Route path="/jobs/:id" element={<JobDetailPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </HashRouter>
  );
}

export default App;
