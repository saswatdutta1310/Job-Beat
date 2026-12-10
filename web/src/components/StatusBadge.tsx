import type { ComponentType, SVGProps } from "react";
import type { JobStatus, RunStatus } from "../api/client";
import {
  AlertOctagonIcon,
  CheckCircleIcon,
  ClockAlertIcon,
  HelpCircleIcon,
} from "./Icons";

export type BadgeStatus = JobStatus | RunStatus | "online" | "offline";

const STATUS_META: Record<
  BadgeStatus,
  { label: string; Icon: ComponentType<SVGProps<SVGSVGElement>> }
> = {
  ok: { label: "OK", Icon: CheckCircleIcon },
  success: { label: "Success", Icon: CheckCircleIcon },
  online: { label: "Online", Icon: CheckCircleIcon },
  failing: { label: "Failing", Icon: AlertOctagonIcon },
  failed: { label: "Failed", Icon: AlertOctagonIcon },
  offline: { label: "Offline", Icon: AlertOctagonIcon },
  late: { label: "Late", Icon: ClockAlertIcon },
  missed: { label: "Missed", Icon: ClockAlertIcon },
  unknown: { label: "Unknown", Icon: HelpCircleIcon },
  running: { label: "Running", Icon: ClockAlertIcon },
};

export function StatusBadge({
  status,
  label,
}: {
  status: BadgeStatus;
  label?: string;
}) {
  const meta = STATUS_META[status];
  const Icon = meta.Icon;
  return (
    <span className="status-badge" data-status={status}>
      <Icon />
      <span>{label ?? meta.label}</span>
    </span>
  );
}
