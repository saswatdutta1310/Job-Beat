import { useQuery } from "@tanstack/react-query";
import { ApiError, fetchFleet, fetchJob, fetchRuns } from "./client";

export const POLL_INTERVAL_MS = 10_000;

function retryUnlessNotFound(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status === 404) {
    return false;
  }
  return failureCount < 1;
}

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
    retry: retryUnlessNotFound,
  });
}

export function useRuns(id: string | undefined, limit = 50) {
  return useQuery({
    queryKey: ["runs", id, limit],
    queryFn: () => fetchRuns(id!, limit),
    enabled: Boolean(id),
    refetchInterval: POLL_INTERVAL_MS,
    retry: retryUnlessNotFound,
  });
}
