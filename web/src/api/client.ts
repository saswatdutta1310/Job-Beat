import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

export type Fleet = components["schemas"]["Fleet"];
export type FleetSummary = components["schemas"]["FleetSummary"];
export type Host = components["schemas"]["Host"];
export type Job = components["schemas"]["Job"];
export type JobDetail = components["schemas"]["JobDetail"];
export type JobSource = components["schemas"]["JobSource"];
export type JobStatus = components["schemas"]["JobStatus"];
export type Run = components["schemas"]["Run"];
export type RunStatus = components["schemas"]["RunStatus"];
export type Diagnosis = components["schemas"]["Diagnosis"];
export type DiagnosisKind = components["schemas"]["DiagnosisKind"];
export type Evidence = components["schemas"]["Evidence"];
export type SetupInfo = components["schemas"]["SetupInfo"];

export const apiClient = createClient<paths>({
  baseUrl: "",
});

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function formatApiError(error: unknown, status: number): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail: unknown }).detail;
    if (typeof detail === "string") {
      return detail;
    }
  }
  if (status >= 502 && status <= 504) {
    return `Upstream server unavailable (HTTP ${status})`;
  }
  return `HTTP ${status}`;
}

export function fetchHealthz(): Promise<Record<string, string>> {
  return unwrap(apiClient.GET("/healthz"));
}

export async function login(password: string): Promise<void> {
  const { response, error } = await apiClient.POST("/api/v1/login", {
    body: { password },
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    if (error && typeof error === "object" && "detail" in error) {
      detail = String((error as { detail: unknown }).detail);
    }
    throw new ApiError(detail, response.status);
  }
}

export async function logout(): Promise<void> {
  await apiClient.POST("/api/v1/logout");
}

async function unwrap<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await promise;
  if (!response.ok || data === undefined) {
    // 401 from a data endpoint: the session is gone -> send the user to the
    // login page. (login() above bypasses unwrap so a wrong password never
    // triggers this redirect.)
    if (response.status === 401 && window.location.hash !== "#/login") {
      window.location.hash = "#/login";
    }
    throw new ApiError(formatApiError(error, response.status), response.status);
  }
  return data;
}

export function fetchFleet(): Promise<Fleet> {
  return unwrap(apiClient.GET("/api/v1/fleet"));
}

export function fetchJob(jobId: string): Promise<JobDetail> {
  return unwrap(
    apiClient.GET("/api/v1/jobs/{job_id}", {
      params: { path: { job_id: jobId } },
    }),
  );
}

export function fetchRuns(jobId: string, limit = 50): Promise<Run[]> {
  return unwrap(
    apiClient.GET("/api/v1/jobs/{job_id}/runs", {
      params: { path: { job_id: jobId }, query: { limit } },
    }),
  );
}

export function fetchSetup(): Promise<SetupInfo> {
  return unwrap(apiClient.GET("/api/v1/setup"));
}
