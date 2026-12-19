import { useAuthStore } from "./auth";

const BASE_URL = "/api/v1";

export class ApiError extends Error {
  status: number;
  code: string;
  detail: string;

  constructor(status: number, code: string, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

// Single-flight promise mutex to deduplicate concurrent refresh calls
let refreshPromise: Promise<string | null> | null = null;

export async function silentRefreshToken(): Promise<string | null> {
  if (refreshPromise) {
    return refreshPromise;
  }

  refreshPromise = (async () => {
    try {
      const refreshRes = await fetch(`${BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: {
          "X-Requested-With": "XMLHttpRequest",
        },
      });

      if (!refreshRes.ok) {
        return null;
      }

      const refreshData = await refreshRes.json();
      const newToken = refreshData.access_token;
      if (newToken) {
        useAuthStore.getState().setAccessToken(newToken);
      }
      return newToken;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
}

function buildHeaders(options: RequestInit, token: string | null): Headers {
  const headers = new Headers(options.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (!headers.has("Content-Type") && options.body !== undefined && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  return headers;
}

/**
 * fetch() with the bearer token attached and a single silent refresh + retry on 401.
 * Use this for requests that need the raw Response (streams, blobs, uploads);
 * use apiClient() for JSON endpoints.
 */
export async function authFetch(endpoint: string, options: RequestInit = {}): Promise<Response> {
  const url = endpoint.startsWith("http") || endpoint.startsWith("/api/") ? endpoint : `${BASE_URL}${endpoint}`;

  const doFetch = (token: string | null) =>
    fetch(url, {
      ...options,
      credentials: options.credentials || "include",
      headers: buildHeaders(options, token),
    });

  const response = await doFetch(useAuthStore.getState().accessToken);
  if (response.status !== 401 || url.includes("/auth/")) {
    return response;
  }

  // silentRefreshToken is single-flight, so concurrent 401s share one refresh call
  const newToken = await silentRefreshToken();
  if (!newToken) {
    useAuthStore.getState().logout();
    throw new ApiError(401, "UNAUTHORIZED", "Session expired. Please log in again.");
  }

  const retryResponse = await doFetch(newToken);
  if (retryResponse.status === 401) {
    useAuthStore.getState().logout();
    throw new ApiError(401, "UNAUTHORIZED", "Session expired. Please log in again.");
  }
  return retryResponse;
}

async function toApiError(response: Response): Promise<ApiError> {
  const errorData = await response.json().catch(() => ({}));
  return new ApiError(
    response.status,
    errorData.code || "ERROR",
    errorData.detail || errorData.title || "An unexpected error occurred"
  );
}

export async function apiClient<T = any>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  // Only a failed refresh (or a 401 after refreshing) ends the session; any other
  // error on the retried request is surfaced as a normal ApiError.
  const response = await authFetch(endpoint, options);

  if (!response.ok) {
    throw await toApiError(response);
  }

  if (response.status === 204) {
    return {} as T;
  }

  const text = await response.text();
  return (text ? JSON.parse(text) : {}) as T;
}
