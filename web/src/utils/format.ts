export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "—";
  }
  if (seconds < 0) {
    return "0s";
  }
  if (seconds > 0 && seconds < 1) {
    return `${Math.round(seconds * 1000)}ms`;
  }

  const total = Math.round(seconds);
  if (total < 60) {
    return `${total}s`;
  }

  if (total < 3600) {
    const minutes = Math.floor(total / 60);
    const remSeconds = total % 60;
    if (remSeconds === 0) {
      return `${minutes}m`;
    }
    return `${minutes}m ${String(remSeconds).padStart(2, "0")}s`;
  }

  const hours = Math.floor(total / 3600);
  const remMinutes = Math.floor((total % 3600) / 60);
  if (remMinutes === 0) {
    return `${hours}h`;
  }
  return `${hours}h ${String(remMinutes).padStart(2, "0")}m`;
}

export function formatRelativeTime(
  iso: string | null | undefined,
  nowMs: number = Date.now(),
): string {
  if (!iso) {
    return "Never";
  }
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) {
    return "—";
  }

  const diffSeconds = Math.round((nowMs - ts) / 1000);
  const abs = Math.abs(diffSeconds);

  if (abs < 5) {
    return diffSeconds >= 0 ? "just now" : "in moments";
  }

  let unitValue: string;
  if (abs < 60) {
    unitValue = `${abs}s`;
  } else if (abs < 3600) {
    unitValue = `${Math.floor(abs / 60)}m`;
  } else if (abs < 86_400) {
    unitValue = `${Math.floor(abs / 3600)}h`;
  } else {
    unitValue = `${Math.floor(abs / 86_400)}d`;
  }

  return diffSeconds >= 0 ? `${unitValue} ago` : `in ${unitValue}`;
}

const ABS_TIME_FMT = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
  timeZoneName: "short",
});

export function formatAbsoluteTime(iso: string | null | undefined): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return ABS_TIME_FMT.format(date);
}

const CLOCK_TIME_FMT = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function formatClockTime(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return CLOCK_TIME_FMT.format(date);
}
