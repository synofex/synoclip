/**
 * What a pasted link looks like, copied from the current app so both treat links the same way.
 *  - "channel": a streamer's page, not a video
 *  - "invalid": not a link to one of the supported sites
 *  - "full": a complete video link: it can be looked up at once
 *  - "partial": a supported site but maybe still being typed: looked up when typing stops
 */
export type LinkKind = "channel" | "invalid" | "full" | "partial";

const channel = /^(https?:\/\/)?(www\.)?(twitch\.tv|kick\.com)\/[A-Za-z0-9_]+\/?$/;
const youtubeChannel = /youtube\.com\/(@[^/]+|channel\/[^/]+)\/?(live|videos|streams)?\/?$/;
const bilibiliChannel =
  /^(https?:\/\/)?(space\.bilibili\.com\/\d+|live\.bilibili\.com\/(h5\/)?\d+)\/?([?#].*)?$/;
const supported =
  /^https?:\/\/([\w-]+\.)*(youtube\.com|youtu\.be|twitch\.tv|kick\.com|bilibili\.com|bilibili\.tv|b23\.tv)\//i;
const complete =
  /[?&]v=[\w-]{11}\b|youtu\.be\/[\w-]{11}\b|\/(shorts|live|embed)\/[\w-]{11}\b|twitch\.tv\/videos\/\d{6,}|clips\.twitch\.tv\/\w|twitch\.tv\/\w+\/clip\/\w|kick\.com\/[\w-]+\/(videos?|clips?)\/[\w-]{6,}|bilibili\.com\/(\w{2}\/)?video\/(BV[0-9A-Za-z]{10}|av\d+)|bilibili\.tv\/(\w{2}\/)?video\/\d+|b23\.tv\/[\w-]{4,}/i;

export function classifyLink(value: string): LinkKind {
  const text = value.trim();
  if (channel.test(text) || youtubeChannel.test(text) || bilibiliChannel.test(text))
    return "channel";
  if (!supported.test(text)) return "invalid";
  return complete.test(text) ? "full" : "partial";
}

export const CHANNEL_NOTE =
  "That's a channel page, not a video. To capture their streams, add them as a streamer and start a live capture.";
export const INVALID_NOTE = "Paste a full YouTube, Twitch, Kick or Bilibili video link.";

/** The details of a link, looked up by the server. One quiet retry when the request itself dropped. */
export async function lookUp<T>(fetcher: (path: string) => Promise<T>, url: string): Promise<T> {
  const path = `/api/preview?url=${encodeURIComponent(url)}`;
  try {
    return await fetcher(path);
  } catch (caught) {
    if (!(caught instanceof TypeError)) throw caught;
    await new Promise((resolve) => setTimeout(resolve, 800));
    try {
      return await fetcher(path);
    } catch (again) {
      throw new Error(
        again instanceof TypeError
          ? "Couldn't reach Syno Clips to check that link. Check your connection and paste it again."
          : again instanceof Error
            ? again.message
            : "Could not open that video.",
      );
    }
  }
}
