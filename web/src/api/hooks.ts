import { useQuery } from "@tanstack/react-query";
import { fetchFleet, fetchJob, fetchRuns } from "./client";

export const POLL_INTERVAL_MS = 10_000;

export function useFleet() {
  return useQuery({
    queryKey: ["fleet"],
    queryFn: fetchFleet,
    refetchInterval: POLL_INTERVAL_MS,
  });
}

export function useJob(id: string | undefined) {
  return useQuery({
    queryKey: ["job", id],
    queryFn: () => fetchJob(id!),
    enabled: Boolean(id),
    refetchInterval: POLL_INTERVAL_MS,
  });
}

export function useRuns(id: string | undefined, limit = 50) {
  return useQuery({
    queryKey: ["runs", id, limit],
    queryFn: () => fetchRuns(id!, limit),
    enabled: Boolean(id),
    refetchInterval: POLL_INTERVAL_MS,
  });
}
