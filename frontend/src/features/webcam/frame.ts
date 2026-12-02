/**
 * A still picture from the person's own video file, taken in the browser (the file is never sent anywhere for this),
 * as an address the webcam marker can show. Resolves to a blob: address; the caller may revoke it when done.
 */
export function fileStill(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const source = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.muted = true;
    video.preload = "auto";
    video.playsInline = true;
    const finish = (error?: Error) => {
      URL.revokeObjectURL(source);
      if (error) reject(error);
    };
    video.onerror = () =>
      finish(new Error("That video could not be read to take a picture of it."));
    video.onloadedmetadata = () => {
      // a moment in, where the picture is not yet black
      video.currentTime = Math.min(2, Math.max(0, (video.duration || 0) * 0.1));
    };
    video.onseeked = () => {
      try {
        const canvas = document.createElement("canvas");
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        canvas.getContext("2d")?.drawImage(video, 0, 0);
        canvas.toBlob(
          (blob) => {
            if (blob) {
              resolve(URL.createObjectURL(blob));
              finish();
            } else finish(new Error("Could not take a picture of that video."));
          },
          "image/jpeg",
          0.9,
        );
      } catch {
        finish(new Error("Could not take a picture of that video."));
      }
    };
    video.src = source;
  });
}
