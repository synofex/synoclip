import { ApiError, api } from "@/shared/api/client";
import type { ClipOptions } from "@/features/video-setup/types";

interface UploadStart {
  id: string;
  part: number;
  parts: number;
}

export async function uploadProjectVideo<T>(
  file: File,
  purpose: "edit" | "schedule",
  onProgress: (progress: number) => void,
) {
  const started = await api<UploadStart>("/api/upload/start", {
    method: "POST",
    body: JSON.stringify({ name: file.name, size: file.size, purpose }),
  });
  const sent = Array.from({ length: started.parts }, () => 0);
  let next = 0;
  let stopped = false;
  const show = () =>
    onProgress(
      Math.min(
        99,
        Math.round(
          (sent.reduce((total, value) => total + value, 0) / file.size) * 100,
        ),
      ),
    );
  const sendPart = async (index: number) => {
    const body = file.slice(
      index * started.part,
      Math.min(file.size, (index + 1) * started.part),
    );
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try {
        await sendRequest(
          "PUT",
          `/api/upload/${started.id}/${index}`,
          body,
          (value) => {
            sent[index] = value;
            show();
          },
        );
        sent[index] = body.size;
        show();
        return;
      } catch (error) {
        sent[index] = 0;
        if (
          error instanceof ApiError &&
          error.status >= 400 &&
          error.status < 500 &&
          ![408, 429].includes(error.status)
        )
          throw error;
        if (attempt === 3) throw error;
        await new Promise((resolve) =>
          window.setTimeout(resolve, 1_000 * (attempt + 1)),
        );
      }
    }
  };
  const worker = async () => {
    while (!stopped && next < started.parts) {
      const index = next;
      next += 1;
      await sendPart(index);
    }
  };
  try {
    await Promise.all([worker(), worker()]);
    const result = await api<T>(`/api/upload/${started.id}/finish`, {
      method: "POST",
      body: "{}",
    });
    onProgress(100);
    return result;
  } catch (error) {
    stopped = true;
    await api(`/api/upload/${started.id}`, { method: "DELETE" }).catch(
      () => undefined,
    );
    throw error;
  }
}

function xhrMessage(request: XMLHttpRequest, fallback: string) {
  try {
    const body = JSON.parse(request.responseText) as { detail?: unknown };
    return typeof body.detail === "string" ? body.detail : fallback;
  } catch {
    return fallback;
  }
}

function sendRequest(
  method: string,
  path: string,
  body: XMLHttpRequestBodyInit,
  onProgress?: (sent: number, total: number) => void,
) {
  return new Promise<void>((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open(method, path);
    request.withCredentials = true;
    if (method === "PUT")
      request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = (event) =>
      onProgress?.(event.loaded, event.total || 0);
    request.onload = () => {
      if (request.status >= 200 && request.status < 300) resolve();
      else
        reject(
          new ApiError(xhrMessage(request, "Upload failed."), request.status),
        );
    };
    request.onerror = () =>
      reject(new Error("Upload failed. Check your connection."));
    request.send(body);
  });
}

export async function uploadVideo(
  file: File,
  options: ClipOptions,
  creator: string,
  partSizeMb: number,
  onProgress: (progress: number) => void,
  webcam?: { cam: unknown; game: unknown } | null,
) {
  if (!partSizeMb || file.size <= partSizeMb * 1_048_576) {
    const form = new FormData();
    form.append("file", file);
    form.append("options", JSON.stringify(options));
    form.append("creator", creator);
    if (webcam) form.append("webcam", JSON.stringify(webcam));
    await sendRequest("POST", "/api/upload", form, (sent, total) =>
      onProgress(total ? Math.round((sent / total) * 100) : 0),
    );
    return;
  }

  const started = await api<UploadStart>("/api/upload/start", {
    method: "POST",
    body: JSON.stringify({
      name: file.name,
      size: file.size,
      options,
      creator,
      ...(webcam ? { webcam } : {}),
    }),
  });
  const sent = Array.from({ length: started.parts }, () => 0);
  let next = 0;
  let stopped = false;
  const show = () =>
    onProgress(
      Math.min(
        99,
        Math.round(
          (sent.reduce((total, value) => total + value, 0) / file.size) * 100,
        ),
      ),
    );
  const sendPart = async (index: number) => {
    const body = file.slice(
      index * started.part,
      Math.min(file.size, (index + 1) * started.part),
    );
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try {
        await sendRequest(
          "PUT",
          `/api/upload/${started.id}/${index}`,
          body,
          (value) => {
            sent[index] = value;
            show();
          },
        );
        sent[index] = body.size;
        show();
        return;
      } catch (error) {
        sent[index] = 0;
        if (
          error instanceof ApiError &&
          error.status >= 400 &&
          error.status < 500 &&
          ![408, 429].includes(error.status)
        )
          throw error;
        if (attempt === 3) throw error;
        await new Promise((resolve) =>
          window.setTimeout(resolve, 1_000 * (attempt + 1)),
        );
      }
    }
  };
  const worker = async () => {
    while (!stopped && next < started.parts) {
      const index = next;
      next += 1;
      await sendPart(index);
    }
  };
  try {
    await Promise.all([worker(), worker()]);
    await api(`/api/upload/${started.id}/finish`, {
      method: "POST",
      body: "{}",
    });
    onProgress(100);
  } catch (error) {
    stopped = true;
    await api(`/api/upload/${started.id}`, { method: "DELETE" }).catch(
      () => undefined,
    );
    throw error;
  }
}
