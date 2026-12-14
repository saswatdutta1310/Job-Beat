import { useQuery } from "@tanstack/react-query";
import { ApiError, fetchFleet, fetchHealthz, fetchJob, fetchRuns, fetchSetup } from "./client";

export const POLL_INTERVAL_MS = 10_000;

export function useAuthMode() {
  return useQuery({
    queryKey: ["healthz"],
    queryFn: fetchHealthz,
    // auth mode only changes on server restart; no need to poll
    staleTime: Infinity,
    retry: false,
  });
}

function retryUnlessNotFound(failureCount: number, error: unknown): boolean {
  // 404 is final (no such job); 401 is final (login redirects, retrying is pointless)
  if (
    error instanceof ApiError &&
    (error.status === 404 || error.status === 401)
  ) {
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

export function useSetup() {
  return useQuery({
    queryKey: ["setup"],
    queryFn: fetchSetup,
    retry: retryUnlessNotFound,
  });
}
