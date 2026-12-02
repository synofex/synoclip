export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
  });

  const contentType = response.headers.get("content-type") || "";
  const text = response.status === 204 ? "" : await response.text();
  let body: unknown = text;
  if (text && contentType.includes("application/json")) {
    try {
      body = JSON.parse(text) as unknown;
    } catch {
      throw new ApiError("The server returned an invalid response.", response.status || 500);
    }
  }

  if (!response.ok) {
    const detail =
      typeof body === "object" && body !== null && "detail" in body
        ? String((body as { detail: unknown }).detail)
        : typeof body === "string" && body
          ? body
          : `Request failed (${response.status})`;
    throw new ApiError(detail, response.status);
  }

  return (text ? body : undefined) as T;
}
