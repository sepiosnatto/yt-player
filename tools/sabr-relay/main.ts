// YT-player SABR relay sidecar (Deno / TypeScript).
//
// Receives YouTube SABR streams directly via youtubei.js + googlevideo
// and relays video/audio over localhost HTTP for mpv, avoiding the
// throttling seen on yt-dlp direct URLs.
//
// Usage:
//   deno run --allow-net --allow-read=<cookies.txt> main.ts \
//     --video-id <id> --cookies <cookies.txt> \
//     [--height 1080] [--start 0] [--port 0]
//
// stdout protocol (one JSON object per line for events):
//   success: {"event":"ready","port":N,"videoItag":...,"audioItag":...,
//             "height":...,"start":<seconds>}
//   failure: {"event":"error","message":"..."}  (then exit 1)
// All other log lines go to stdout with a "[sabr-relay]" prefix.
// Cookie values, signed URLs and tokens are never printed; URLs in
// error text are masked.
//
// Confirmed on the real machine (spike v6, 2027-01-01):
// - WEB client + cookies (youtube.com entries only, deduped by name)
//   works: 119.9 Mbps, h264/mp4 1080p itag 137 + aac itag 140,
//   no ~60s cutoff.
// - ANDROID_VR + cookies returns HTTP 400.
// - No cookies returns LOGIN_REQUIRED (bot check).
// So this sidecar always uses WEB + cookies; both are mandatory.
import { Constants, Innertube, Platform, YTNodes } from "youtubei.js";
import { SabrStream } from "googlevideo/sabr-stream";
import { buildSabrFormat, EnabledTrackTypes } from "googlevideo/utils";

Platform.shim.eval = async (data: { output: string }) =>
  new Function(data.output)();

const PREFIX = "[sabr-relay]";

function log(message: string): void {
  console.log(`${PREFIX} ${message}`);
}

// Mask URLs so signed streaming URLs never reach stdout.
function sanitize(text: string): string {
  return text.replace(/https?:\/\/[^\s"']+/g, "<url>");
}

function fail(message: string): never {
  console.log(JSON.stringify({ event: "error", message: sanitize(message) }));
  Deno.exit(1);
}

// ---- arguments -----------------------------------------------------------

function argValue(name: string): string | undefined {
  const i = Deno.args.indexOf(name);
  return i >= 0 ? Deno.args[i + 1] : undefined;
}

const videoId = argValue("--video-id");
const cookiesPath = argValue("--cookies");
if (!videoId) fail("missing required --video-id <id>");
if (!cookiesPath) {
  fail("missing required --cookies <path> (WEB client needs cookies; " +
    "without them the player request returns LOGIN_REQUIRED)");
}

function numArg(name: string, dflt: number): number {
  const raw = argValue(name);
  if (raw === undefined) return dflt;
  const value = Number(raw);
  if (!Number.isFinite(value)) fail(`${name} must be a number, got: ${raw}`);
  return value;
}

const maxHeight = numArg("--height", 1080);
const startSec = numArg("--start", 0);
const requestedPort = numArg("--port", 0);
if (!Number.isInteger(maxHeight) || maxHeight <= 0) {
  fail(`--height must be a positive integer, got: ${maxHeight}`);
}
if (startSec < 0) fail(`--start must be >= 0 seconds, got: ${startSec}`);
if (!Number.isInteger(requestedPort) || requestedPort < 0 || requestedPort > 65535) {
  fail(`--port must be an integer in 0..65535 (0 = auto), got: ${requestedPort}`);
}

// ---- cookies -------------------------------------------------------------

async function loadCookies(path: string): Promise<string> {
  const text = await Deno.readTextFile(path);
  // youtube.com cookies only, deduped by name. Merging google.com
  // cookies produces duplicate names (SID/SAPISID/...) with possibly
  // different values; youtubei.js extracts SAPISID from this string
  // to build SAPISIDHASH, so duplicates can break auth and yield
  // HTTP 400 (spike v5 -> v6). Values are never printed.
  const byName = new Map<string, string>();
  for (const line of text.split(/\r?\n/)) {
    if (!line || (line.startsWith("#") && !line.startsWith("#HttpOnly_"))) continue;
    const f = line.replace(/^#HttpOnly_/, "").split("\t");
    if (f.length < 7) continue;
    const [domain, , , , , name, ...rest] = f;
    if (!/(^|\.)youtube\.com$/.test(domain.replace(/^\./, ""))) continue;
    if (name && !byName.has(name)) byName.set(name, rest.join("\t"));
  }
  if (!byName.size) throw new Error("no youtube.com cookies found in file");
  log(`cookies: loaded ${byName.size} youtube.com entries (deduped, values not shown); ` +
    `SAPISID present: ${byName.has("SAPISID")}`);
  return [...byName].map(([n, v]) => `${n}=${v}`).join("; ");
}

// ---- format attempts -----------------------------------------------------
// h264/mp4 at the height cap + aac first (the combination confirmed on
// the real machine), then vp9/webm + opus, then 720p fallbacks.
// buildSabrFormat() + preference-based selection, like googlevideo's
// downloader example; hand-mapped formats lack codecCode etc. and the
// server answers sabr.no_video_selected (spike v2 -> v3).
type Attempt = {
  label: string;
  video: { container: string; quality: string; preferredVideoCodec: string };
  audio: { container: string; dynamicRangeCompression: boolean };
};

const attempts: Attempt[] = [
  {
    label: `h264/mp4 ${maxHeight}p + aac`,
    video: { container: "mp4", quality: `${maxHeight}p`, preferredVideoCodec: "h264" },
    audio: { container: "mp4", dynamicRangeCompression: false },
  },
  {
    label: `vp9/webm ${maxHeight}p + opus`,
    video: { container: "webm", quality: `${maxHeight}p`, preferredVideoCodec: "vp9" },
    audio: { container: "webm", dynamicRangeCompression: false },
  },
];
if (maxHeight > 720) {
  // Skip the 720p fallbacks when the cap is already <= 720p; they
  // would just repeat the attempts above.
  attempts.push(
    {
      label: "h264/mp4 720p + aac",
      video: { container: "mp4", quality: "720p", preferredVideoCodec: "h264" },
      audio: { container: "mp4", dynamicRangeCompression: false },
    },
    {
      label: "vp9/webm 720p + opus",
      video: { container: "webm", quality: "720p", preferredVideoCodec: "vp9" },
      audio: { container: "webm", dynamicRangeCompression: false },
    },
  );
}

// ---- stream helpers ------------------------------------------------------

type AnyStream = ReadableStream<Uint8Array>;

// Backpressure bounds. googlevideo's SabrStream already pauses its
// network read loop while a track queue is at its high-water mark
// (waitForDrain / Track.streamFull in 5.2.0), but only for locked
// streams; confirmFirstChunk + the wrapper below keep both tracks
// locked from the start, so the fetch loop only pulls as mpv (via
// the localhost HTTP response) consumes. Pin the marks explicitly
// instead of relying on library defaults (16MiB video / ~2-3MiB
// audio in 5.2.0) so a library update cannot silently unbound the
// queue. The wrapper queue is bounded separately and chunks are
// sliced so one large segment cannot sit whole in the HTTP queue.
const VIDEO_HIGH_WATER_MARK = 16 * 1024 * 1024;
const AUDIO_HIGH_WATER_MARK = 2 * 1024 * 1024;
const RELAY_QUEUE_HIGH_WATER_MARK = 1024 * 1024;
const RELAY_SLICE_BYTES = 256 * 1024;

type RelayStats = {
  label: string;
  upstreamBytes: number;   // read from googlevideo
  downstreamBytes: number; // enqueued toward mpv
};

function newStats(label: string): RelayStats {
  return { label, upstreamBytes: 0, downstreamBytes: 0 };
}

function boundedRelayStream(
  first: Uint8Array,
  rest: AnyStream,
  stats: RelayStats,
): AnyStream {
  const reader = rest.getReader();
  let pending: Uint8Array | null = first;
  let offset = 0;
  return new ReadableStream({
    async pull(controller) {
      try {
        if (!pending) {
          const { done, value } = await reader.read();
          if (done) {
            controller.close();
            return;
          }
          stats.upstreamBytes += value.byteLength;
          pending = value;
          offset = 0;
        }
        const slice = pending.subarray(
          offset,
          Math.min(pending.byteLength, offset + RELAY_SLICE_BYTES),
        );
        offset += slice.byteLength;
        if (offset >= pending.byteLength) pending = null;
        stats.downstreamBytes += slice.byteLength;
        controller.enqueue(slice);
      } catch (e) {
        controller.error(e);
      }
    },
    cancel: () => reader.cancel().catch(() => {}),
  }, new ByteLengthQueuingStrategy({
    highWaterMark: RELAY_QUEUE_HIGH_WATER_MARK,
  }));
}

// Wait for the first chunk so a format attempt is only accepted once
// data actually flows; the chunk is put back in front of the stream.
async function confirmFirstChunk(
  stream: AnyStream,
  label: string,
  stats: RelayStats,
): Promise<AnyStream> {
  const reader = stream.getReader();
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const first = await Promise.race([
      reader.read(),
      new Promise<never>((_, reject) => {
        timer = setTimeout(
          () => reject(new Error(`no first ${label} chunk within 25s`)),
          25_000,
        );
      }),
    ]);
    if (first.done || !first.value) {
      throw new Error(`${label} stream ended before first chunk`);
    }
    stats.upstreamBytes += first.value.byteLength;
    reader.releaseLock();
    return boundedRelayStream(first.value, stream, stats);
  } catch (e) {
    await reader.cancel().catch(() => {});
    throw e;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

// ---- player request ------------------------------------------------------
// Reload handler like googlevideo's downloader example
// (examples/downloader/utils/sabr-stream-factory.ts). The server can
// request a player-response reload at any time; without
// callbacks.onReloadPlayerResponse SabrStream throws
// "Streaming data reload requested but no handler was found".
let reloadCount = 0;

async function fetchPlayer(yt: never, reloadCtx?: unknown) {
  const y = yt as {
    actions: unknown;
    session: {
      player?: {
        signature_timestamp?: number;
        decipher: (u: string) => Promise<string>;
      };
    };
  };
  const endpoint = new YTNodes.NavigationEndpoint(
    { watchEndpoint: { videoId } } as never,
  );
  const extra: Record<string, unknown> = {
    playbackContext: {
      contentPlaybackContext: {
        vis: 0,
        splay: false,
        signatureTimestamp: y.session.player?.signature_timestamp,
      },
      ...(reloadCtx ? { reloadPlaybackContext: reloadCtx } : {}),
    },
    contentCheckOk: true,
    racyCheckOk: true,
    client: "WEB",
  };
  return await (endpoint as never as {
    call: (a: unknown, o: unknown) => Promise<Record<string, unknown>>;
  }).call(y.actions, { ...extra, parse: true });
}

function streamingParts(info: Record<string, unknown>) {
  const sd = info.streaming_data as Record<string, unknown> | undefined;
  const ustreamer = (info as {
    player_config?: {
      media_common_config?: {
        media_ustreamer_request_config?: {
          video_playback_ustreamer_config?: string;
        };
      };
    };
  }).player_config?.media_common_config?.media_ustreamer_request_config
    ?.video_playback_ustreamer_config;
  return { sd, ustreamer };
}

// ---- relay setup ---------------------------------------------------------

type Relay = {
  videoStream: AnyStream;
  audioStream: AnyStream;
  videoItag: unknown;
  audioItag: unknown;
  height: number;
  videoMime: string | undefined;
  audioMime: string | undefined;
  actualStartSec: number | null;
  stats: RelayStats[];
};

async function createRelay(): Promise<Relay> {
  const cookie = await loadCookies(cookiesPath as string);
  const yt = await Innertube.create(
    { client_type: "WEB", cookie } as never,
  );
  log(`session client: ${yt.session.context.client.clientName} ` +
    `${yt.session.context.client.clientVersion} (with cookies)`);

  // One player request total, reused across format attempts. Repeated
  // player requests likely trip the bot check (spike v4 -> v5); the
  // only refetch is a server-requested reload via the callback below.
  // LOGIN_REQUIRED / 400 therefore abort immediately, no retry loop.
  const info = await fetchPlayer(yt as never);
  const { sd, ustreamer } = streamingParts(info);
  const status = (info.playability_status as { status?: string } | undefined)
    ?.status;
  if (status === "LOGIN_REQUIRED") {
    throw new Error(
      "LOGIN_REQUIRED even with cookies: bot check; wait a while " +
        "(it can cover the IP for ~30min) and retry once",
    );
  }
  if (!sd?.server_abr_streaming_url) {
    throw new Error(
      `no server_abr_streaming_url (playability=${status ?? "?"})`,
    );
  }
  if (!ustreamer) throw new Error("no video_playback_ustreamer_config");

  const formats = (sd.adaptive_formats as never[]).map((f) =>
    buildSabrFormat(f as never)
  );
  const clientNameId = Number(
    (Constants as never as { CLIENT_NAME_IDS?: Record<string, string> })
      .CLIENT_NAME_IDS?.[yt.session.context.client.clientName] ?? 1, // 1 = WEB
  );
  const serverAbrStreamingUrl = await yt.session.player.decipher(
    sd.server_abr_streaming_url as string,
  );

  let lastError: unknown;
  for (const [idx, attempt] of attempts.entries()) {
    if (idx > 0) await new Promise((r) => setTimeout(r, 3000));
    let stream: SabrStream | undefined;
    try {
      stream = new SabrStream({
        videoId,
        serverAbrStreamingUrl,
        videoPlaybackUstreamerConfig: ustreamer,
        clientInfo: {
          clientName: clientNameId,
          clientVersion: yt.session.context.client.clientVersion,
        },
        formats,
        videoHighWaterMark: VIDEO_HIGH_WATER_MARK,
        audioHighWaterMark: AUDIO_HIGH_WATER_MARK,
        callbacks: {
          onReloadPlayerResponse: async (reloadCtx: unknown) => {
            reloadCount++;
            log(`reload requested (#${reloadCount}); refetching player response`);
            const fresh = await fetchPlayer(yt as never, reloadCtx);
            const parts = streamingParts(fresh);
            if (!parts.sd?.server_abr_streaming_url || !parts.ustreamer) {
              throw new Error("reloaded response missing streaming url/config");
            }
            return {
              serverAbrStreamingUrl: await yt.session.player.decipher(
                parts.sd.server_abr_streaming_url as string,
              ),
              videoPlaybackUstreamerConfig: parts.ustreamer,
            };
          },
          onCheckHeartbeat: async (body: unknown) => {
            const res = await (yt as never as {
              actions: {
                execute: (
                  p: string,
                  o: unknown,
                ) => Promise<Record<string, unknown>>;
              };
            }).actions.execute("/player/heartbeat", {
              ...(body as object),
              parse: true,
            });
            const memo = res.playability_status_memo as {
              getType: (t: unknown) => { first: () => Record<string, unknown> };
            } | undefined;
            const live = memo?.getType(YTNodes.LiveStreamability).first() ?? {};
            return {
              status: (res.playability_status as { status?: string } | undefined)
                ?.status,
              displayEndscreen: !!live.display_endscreen,
              offlineSlatePresent: !!live.offline_slate,
              offlineSlateButtonsPresent:
                !!(live.offline_slate as { action_buttons?: unknown[] } | undefined)
                  ?.action_buttons?.length,
              broadcastId: live.broadcast_id,
              pollDelayMs: res.poll_delay_ms,
            };
          },
        },
      } as never);
      // Capture the first delivered segment's start time per track
      // (Track.bufferedRangeSummary.startTimeMs, excluding init
      // segments) so the requested start can be verified instead of
      // trusting it. Without this, a silently ignored start option
      // made the app display the seek target while playing from 0.
      const firstStartMs: Record<string, number> = {};
      (stream as never as {
        on: (e: string, fn: (tc: unknown) => void) => void;
      }).on("trackStateUpdate", (tc: unknown) => {
        const tracks = tc as Record<string, {
          bufferedRangeSummary?: { startTimeMs?: number };
        }>;
        for (const kind of ["video", "audio"]) {
          const ms = tracks[kind]?.bufferedRangeSummary?.startTimeMs;
          if (typeof ms === "number" && !(kind in firstStartMs)) {
            firstStartMs[kind] = ms;
          }
        }
      });
      const result = stream.start({
        videoPreferences: attempt.video,
        audioPreferences: attempt.audio,
        enabledTrackTypes: EnabledTrackTypes.VIDEO_AND_AUDIO,
        isPostLiveDvr: false,
        // startTimeMs is SabrPlaybackOptions' start-position field
        // (googlevideo 5.2.0 sabrStreamTypes.ts; setupStreaming
        // passes it to seekTo()). The earlier startAtMs spelling was
        // silently ignored and streaming always began at 0 while the
        // app rebased the position display (real-machine report
        // 2027-01-01). Always pass it, including 0.
        startTimeMs: Math.round(startSec * 1000),
      } as never) as unknown as {
        videoStream: AnyStream;
        audioStream: AnyStream;
        selectedFormats: {
          videoFormat?: Record<string, unknown>;
          audioFormat?: Record<string, unknown>;
        };
      };
      const sel = result.selectedFormats;
      log(`attempt: ${attempt.label} -> video itag=${sel.videoFormat?.itag} ` +
        `${sel.videoFormat?.mimeType} audio itag=${sel.audioFormat?.itag} ` +
        `${sel.audioFormat?.mimeType}`);
      // Both streams must produce a first chunk before the HTTP
      // server starts, so "ready" means data is actually flowing.
      const videoStats = newStats("video");
      const audioStats = newStats("audio");
      const [videoStream, audioStream] = await Promise.all([
        confirmFirstChunk(result.videoStream, "video", videoStats),
        confirmFirstChunk(result.audioStream, "audio", audioStats),
      ]);
      const knownStarts = Object.values(firstStartMs);
      const actualStartSec = knownStarts.length
        ? Math.min(...knownStarts) / 1000
        : null;
      log(`ok: ${attempt.label} requested_start=${startSec}s ` +
        `actual_start=${actualStartSec === null ? "unknown" : actualStartSec.toFixed(1) + "s"}`);
      if (startSec > 15 && actualStartSec !== null &&
          Math.abs(actualStartSec - startSec) > 30) {
        // Fatal, not a format problem: retrying other formats would
        // just hammer the player endpoint. The app falls back to
        // direct formats at the seek position.
        throw new Error(
          `SABR_START_MISMATCH requested=${startSec}s ` +
          `actual=${actualStartSec.toFixed(1)}s`);
      }
      return {
        videoStream,
        audioStream,
        videoItag: sel.videoFormat?.itag ?? null,
        audioItag: sel.audioFormat?.itag ?? null,
        height: Number(sel.videoFormat?.height) || maxHeight,
        videoMime: sel.videoFormat?.mimeType as string | undefined,
        audioMime: sel.audioFormat?.mimeType as string | undefined,
        actualStartSec,
        stats: [videoStats, audioStats],
      };
    } catch (e) {
      lastError = e;
      try {
        stream?.abort();
      } catch {
        // Already torn down; nothing to clean up.
      }
      const message = e instanceof Error ? e.message : String(e);
      log(`failed: ${attempt.label}: ${sanitize(message)}`);
      // Auth/bot-check failures will not be fixed by another format;
      // stop instead of hammering the server.
      if (/LOGIN_REQUIRED|SABR_START_MISMATCH/.test(message) || /\b400\b/.test(message)) throw e;
    }
  }
  throw lastError instanceof Error ? lastError : new Error(String(lastError));
}

// ---- main ----------------------------------------------------------------

try {
  const relay = await createRelay();
  log(`backpressure caps: googlevideo queue video=` +
    `${VIDEO_HIGH_WATER_MARK / 1048576}MiB audio=` +
    `${AUDIO_HIGH_WATER_MARK / 1048576}MiB, relay queue=` +
    `${RELAY_QUEUE_HIGH_WATER_MARK / 1048576}MiB/track`);
  // Held bytes = read from googlevideo but not yet handed to mpv
  // (wrapper remainder + queue; excludes googlevideo's own capped
  // queue and mpv's cache). For long-video memory checks.
  setInterval(() => {
    const parts = relay.stats.map((st) =>
      `${st.label} served=${(st.downstreamBytes / 1048576).toFixed(1)}MiB ` +
      `held=${((st.upstreamBytes - st.downstreamBytes) / 1024).toFixed(0)}KiB`);
    log(`relay stats: ${parts.join(" ")}`);
  }, 30_000);
  // Each stream can be consumed only once (single SABR session);
  // a second request for the same path gets 409.
  let videoServed = false;
  let audioServed = false;
  Deno.serve({
    port: requestedPort,
    hostname: "127.0.0.1",
    onListen: ({ port }) => {
      log(`relay on http://127.0.0.1:${port}/video and /audio`);
      console.log(JSON.stringify({
        event: "ready",
        port,
        videoItag: relay.videoItag,
        audioItag: relay.audioItag,
        height: relay.height,
        start: startSec,
        actualStart: relay.actualStartSec,
      }));
    },
  }, (req) => {
    const path = new URL(req.url).pathname;
    if (path !== "/video" && path !== "/audio") {
      return new Response("not found", { status: 404 });
    }
    const isVideo = path === "/video";
    if (isVideo ? videoServed : audioServed) {
      log(`${path} requested again; stream already consumed`);
      return new Response("already consumed", { status: 409 });
    }
    if (isVideo) videoServed = true;
    else audioServed = true;
    log(`serving ${path}`);
    return new Response(
      isVideo ? relay.videoStream : relay.audioStream,
      {
        headers: {
          "content-type": (isVideo ? relay.videoMime : relay.audioMime) ??
            "application/octet-stream",
        },
      },
    );
  });
  // The listener keeps the process alive; the parent stops the
  // sidecar by terminating it.
} catch (e) {
  let message = e instanceof Error ? e.message : String(e);
  // InnertubeError carries the response body as .info; include it
  // (sanitized by fail()) so a 400 says why. It contains no cookie
  // or token values.
  const info = (e as { info?: unknown })?.info;
  if (info) {
    const body = (typeof info === "string" ? info : JSON.stringify(info))
      .slice(0, 600);
    message += ` server said: ${body}`;
  }
  fail(message);
}
