import "./Skeletons.css";

export function FleetSkeleton() {
  return (
    <div style={{ display: "grid", gap: "var(--space-5)" }} aria-busy="true" aria-label="Loading fleet">
      <div className="skel-grid-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <div key={i} className="skel-tile">
            <span className="skel" style={{ height: "12px", width: "55%" }} />
            <span className="skel" style={{ height: "28px", width: "36%" }} />
            <span className="skel" style={{ height: "11px", width: "70%" }} />
          </div>
        ))}
      </div>

      <div className="panel">
        <div className="panel-header">
          <span className="skel" style={{ height: "14px", width: "110px" }} />
          <span className="skel" style={{ height: "12px", width: "130px" }} />
        </div>
        <div className="skel-hosts">
          {Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className="skel-host-card">
              <div style={{ display: "flex", justifyContent: "space-between", gap: "0.75rem" }}>
                <span className="skel" style={{ height: "15px", width: "110px" }} />
                <span className="skel skel-pill" style={{ height: "20px", width: "68px" }} />
              </div>
              <span className="skel" style={{ height: "12px", width: "85%" }} />
            </div>
          ))}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header" style={{ flexWrap: "wrap" }}>
          <span className="skel" style={{ height: "30px", width: "min(260px, 100%)" }} />
          <span className="skel" style={{ height: "28px", width: "min(220px, 100%)" }} />
        </div>
        <div>
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="skel-row">
              <span className="skel" style={{ height: "22px", width: "76px" }} />
              <div style={{ display: "grid", gap: "0.35rem" }}>
                <span className="skel" style={{ height: "14px", width: "42%" }} />
                <span className="skel" style={{ height: "11px", width: "68%" }} />
              </div>
              <span className="skel" style={{ height: "14px", width: "70%" }} />
              <span className="skel" style={{ height: "20px", width: "84px" }} />
              <span className="skel" style={{ height: "13px", width: "62px" }} />
              <span className="skel" style={{ height: "14px", width: "54px", justifySelf: "end" }} />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function JobDetailSkeleton() {
  return (
    <div style={{ display: "grid", gap: "var(--space-5)" }} aria-busy="true" aria-label="Loading job detail">
      <div className="panel panel-body" style={{ display: "grid", gap: "var(--space-4)" }}>
        <div style={{ display: "flex", alignItems: "center", gap: "0.75rem" }}>
          <span className="skel" style={{ height: "22px", width: "76px" }} />
          <span className="skel" style={{ height: "26px", width: "180px" }} />
          <span className="skel" style={{ height: "20px", width: "54px" }} />
        </div>
        <span className="skel" style={{ height: "14px", width: "140px" }} />
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
            gap: "var(--space-3)",
            paddingTop: "var(--space-3)",
            borderTop: "1px solid var(--border)",
          }}
        >
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} style={{ display: "grid", gap: "0.35rem" }}>
              <span className="skel" style={{ height: "11px", width: "60%" }} />
              <span className="skel" style={{ height: "24px", width: "90%" }} />
            </div>
          ))}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <span className="skel" style={{ height: "15px", width: "150px" }} />
        </div>
        <div className="panel-body" style={{ display: "grid", gap: "var(--space-3)" }}>
          <span className="skel" style={{ height: "104px", width: "100%" }} />
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <span className="skel" style={{ height: "15px", width: "130px" }} />
        </div>
        <div>
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="skel-row">
              <span className="skel" style={{ height: "22px", width: "76px" }} />
              <span className="skel" style={{ height: "14px", width: "65%" }} />
              <span className="skel" style={{ height: "14px", width: "55%" }} />
              <span className="skel" style={{ height: "14px", width: "40px" }} />
              <span className="skel" style={{ height: "14px", width: "80%" }} />
              <span className="skel" style={{ height: "14px", width: "1px", opacity: 0 }} />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
