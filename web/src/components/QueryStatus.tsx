import { useEffect, useState } from "react";
import { formatAbsoluteTime } from "../utils/format";
import { ClockAlertIcon, RefreshIcon, WifiOffIcon } from "./Icons";
import "./QueryStatus.css";

const STALE_THRESHOLD_MS = 30_000;

export function useFailedSince(isError: boolean, dataUpdatedAt: number): number | null {
  const [failedSince, setFailedSince] = useState<number | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (isError) {
        setFailedSince((prev) => prev ?? Date.now());
      } else {
        setFailedSince(null);
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, [isError, dataUpdatedAt]);

  return isError ? failedSince : null;
}

function formatAgeSeconds(ageMs: number): string {
  const seconds = Math.max(0, Math.floor(ageMs / 1000));
  if (seconds < 60) {
    return `${seconds}s ago`;
  }
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}m ago`;
  }
  return `${Math.floor(seconds / 3600)}h ago`;
}

interface FreshnessIndicatorProps {
  dataUpdatedAt: number;
  isError: boolean;
  isFetching: boolean;
  failedSince: number | null;
  nowMs: number;
}

export function FreshnessIndicator({
  dataUpdatedAt,
  isError,
  isFetching,
  failedSince,
  nowMs,
}: FreshnessIndicatorProps) {
  if (dataUpdatedAt <= 0 && !isError) {
    return (
      <span className="freshness-pill" aria-live="polite">
        <span className="freshness-dot" data-fetching="true" aria-hidden="true" />
        <span>Connecting...</span>
      </span>
    );
  }

  const failedDurationMs =
    isError && failedSince !== null ? Math.max(0, nowMs - failedSince) : 0;
  const isStale = isError && failedDurationMs > STALE_THRESHOLD_MS;
  const ageText =
    dataUpdatedAt > 0 ? formatAgeSeconds(nowMs - dataUpdatedAt) : "never";
  const absTitle =
    dataUpdatedAt > 0
      ? `Last successful poll: ${formatAbsoluteTime(new Date(dataUpdatedAt).toISOString())}`
      : "No successful poll yet";

  return (
    <span
      className="freshness-pill tabular"
      data-stale={isStale}
      data-error={isError}
      title={absTitle}
      aria-live="polite"
    >
      {isStale ? (
        <>
          <ClockAlertIcon />
          <span>Stale · last updated {ageText}</span>
        </>
      ) : isError ? (
        <>
          <WifiOffIcon width={12} height={12} />
          <span>
            {dataUpdatedAt > 0
              ? `Last updated ${ageText} · retrying`
              : "Server unreachable"}
          </span>
        </>
      ) : (
        <>
          <span
            className="freshness-dot"
            data-fetching={isFetching}
            aria-hidden="true"
          />
          <span>Last updated {ageText}</span>
        </>
      )}
    </span>
  );
}

interface UnreachableBannerProps {
  error: unknown;
  onRetry: () => void;
  isFetching: boolean;
  hasStaleData: boolean;
}

export function UnreachableBanner({
  error,
  onRetry,
  isFetching,
  hasStaleData,
}: UnreachableBannerProps) {
  const detail = error instanceof Error ? error.message : String(error);

  return (
    <div className="unreachable-banner" role="alert">
      <div className="unreachable-banner-left">
        <WifiOffIcon className="unreachable-icon" />
        <div className="unreachable-copy">
          <div className="unreachable-title">
            Server unreachable —{" "}
            {hasStaleData
              ? "showing last received snapshot"
              : "waiting for connection"}
          </div>
          <div className="unreachable-detail">
            Automatic polling continues every 10s.{" "}
            <span className="unreachable-error-code">({detail})</span>
          </div>
        </div>
      </div>

      <button
        type="button"
        className="retry-btn"
        onClick={onRetry}
        disabled={isFetching}
      >
        <RefreshIcon />
        <span>{isFetching ? "Retrying..." : "Retry"}</span>
      </button>
    </div>
  );
}
