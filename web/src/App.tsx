import { BrowserRouter, Route, Routes } from "react-router-dom";
import { useFleet } from "./api/hooks";

function HomeRawFleet() {
  const { data, isLoading, isError, error } = useFleet();

  return (
    <main style={{ padding: "1.5rem", fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace" }}>
      <h1>Jobbeat Fleet (Raw)</h1>
      {isLoading && <p>Loading fleet...</p>}
      {isError && (
        <p role="alert" style={{ color: "#f87171" }}>
          Error loading fleet: {error instanceof Error ? error.message : String(error)}
        </p>
      )}
      {data && <pre>{JSON.stringify(data, null, 2)}</pre>}
    </main>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<HomeRawFleet />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;
