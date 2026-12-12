import type { Run } from "../api/client";
import { formatAbsoluteTime, formatDuration } from "../utils/format";

interface DurationSparklineProps {
  runs: Run[];
  baselineSeconds: number | null | undefined;
  selectedRunId?: string | null;
  onSelectRun?: (runId: string) => void;
}

const WIDTH = 480;
const HEIGHT = 104;
const PAD_X = 12;
const PAD_TOP = 14;
const PAD_BOTTOM = 16;

export function DurationSparkline({
  runs,
  baselineSeconds,
  selectedRunId,
  onSelectRun,
}: DurationSparklineProps) {
  const chronological = [...runs]
    .reverse()
    .filter((r): r is Run & { duration_s: number } =>
      r.duration_s !== null && r.duration_s !== undefined && Number.isFinite(r.duration_s),
    );

  if (chronological.length === 0) {
    return (
      <div
        style={{
          padding: "1.25rem",
          textAlign: "center",
          color: "var(--text-dim)",
          fontSize: "0.8125rem",
          border: "1px dashed var(--border)",
          borderRadius: "var(--radius-sm)",
        }}
      >
        No completed run durations recorded yet.
      </div>
    );
  }

  const durations = chronological.map((r) => r.duration_s);
  const baseline =
    baselineSeconds !== null &&
    baselineSeconds !== undefined &&
    Number.isFinite(baselineSeconds) &&
    baselineSeconds > 0
      ? baselineSeconds
      : null;

  const rawMax = Math.max(...durations, baseline ?? 0);
  const maxVal = rawMax > 0 ? rawMax * 1.12 : 1;
  const minVal = 0;
  const plotW = WIDTH - PAD_X * 2;
  const plotH = HEIGHT - PAD_TOP - PAD_BOTTOM;

  const toX = (idx: number) =>
    chronological.length === 1
      ? PAD_X + plotW / 2
      : PAD_X + (idx / (chronological.length - 1)) * plotW;

  const toY = (val: number) => {
    const ratio = (val - minVal) / (maxVal - minVal);
    return PAD_TOP + plotH - ratio * plotH;
  };

  const points = chronological.map((run, idx) => ({
    run,
    x: toX(idx),
    y: toY(run.duration_s),
  }));

  const polylinePoints = points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const baselineY = baseline !== null ? toY(baseline) : null;

  function pointColor(run: Run & { duration_s: number }): string {
    if (run.status === "failed") {
      return "var(--status-failing)";
    }
    if (baseline !== null && run.duration_s > baseline * 3) {
      return "var(--status-late)";
    }
    return "var(--accent)";
  }

  return (
    <div className="sparkline-wrap">
      <svg
        className="sparkline-svg"
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        role="img"
        aria-label={`Run duration trend across last ${chronological.length} runs`}
      >
        {/* Subtle horizontal floor guide */}
        <line
          x1={PAD_X}
          y1={HEIGHT - PAD_BOTTOM}
          x2={WIDTH - PAD_X}
          y2={HEIGHT - PAD_BOTTOM}
          stroke="var(--border)"
          strokeWidth="1"
        />

        {/* Baseline reference line */}
        {baselineY !== null && baseline !== null && (
          <g>
            <line
              x1={PAD_X}
              y1={baselineY}
              x2={WIDTH - PAD_X}
              y2={baselineY}
              stroke="var(--text-dim)"
              strokeWidth="1.25"
              strokeDasharray="4 4"
            />
            <text
              x={PAD_X + 2}
              y={Math.max(11, baselineY - 4)}
              fill="var(--text-dim)"
              fontSize="10"
              fontFamily="var(--font-mono)"
            >
              baseline {formatDuration(baseline)}
            </text>
          </g>
        )}

        {/* Trend polyline */}
        {points.length > 1 && (
          <polyline
            fill="none"
            stroke="var(--border-strong)"
            strokeWidth="1.75"
            strokeLinejoin="round"
            strokeLinecap="round"
            points={polylinePoints}
          />
        )}

        {/* Run markers */}
        {points.map(({ run, x, y }) => {
          const isSelected = run.id === selectedRunId;
          const color = pointColor(run);
          const pointLabel = `Inspect ${run.status} run, ${formatDuration(run.duration_s)}, ${formatAbsoluteTime(run.started_at)}`;
          return (
            <g
              key={run.id}
              className={onSelectRun ? "sparkline-point" : undefined}
              tabIndex={onSelectRun ? 0 : undefined}
              role={onSelectRun ? "button" : undefined}
              aria-label={onSelectRun ? pointLabel : undefined}
              aria-pressed={onSelectRun ? isSelected : undefined}
              style={{ cursor: onSelectRun ? "pointer" : "default" }}
              onClick={() => onSelectRun?.(run.id)}
              onKeyDown={
                onSelectRun
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onSelectRun(run.id);
                      }
                    }
                  : undefined
              }
            >
              {isSelected && (
                <circle
                  cx={x}
                  cy={y}
                  r="7"
                  fill="none"
                  stroke={color}
                  strokeWidth="1.5"
                  opacity="0.55"
                />
              )}
              <circle
                cx={x}
                cy={y}
                r={isSelected ? 4.5 : 3.5}
                fill={color}
                stroke="var(--surface)"
                strokeWidth="1.5"
              >
                <title>
                  {`${formatDuration(run.duration_s)} (${run.status}) · ${formatAbsoluteTime(run.started_at)}`}
                </title>
              </circle>
            </g>
          );
        })}
      </svg>

      <div className="sparkline-legend mono">
        <span>Oldest ({chronological.length} runs)</span>
        <span>Max {formatDuration(Math.max(...durations))}</span>
        <span>Latest</span>
      </div>
    </div>
  );
}
