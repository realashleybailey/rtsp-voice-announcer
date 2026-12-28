#!/usr/bin/env python3
import collections
import http.server
import json
import math
import os
import queue
import signal
import struct
import subprocess
import sys
import threading
import time

SAMPLE_RATE = 8000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000  # 160 samples
BYTES_PER_FRAME = SAMPLES_PER_FRAME * 2           # 320 bytes (s16le mono)
SILENCE_FRAME = b"\x00" * BYTES_PER_FRAME

PIPER_BIN = os.environ.get("PIPER_BIN", "/opt/announce/venv/bin/piper")
PIPER_MODEL = os.environ.get("PIPER_MODEL", "/opt/announce/en_GB-alba-medium.onnx")
RTSP_URL = os.environ.get("ANNOUNCE_RTSP_URL", "rtsp://127.0.0.1:554/announce")
HTTP_PORT = int(os.environ.get("ANNOUNCE_HTTP_PORT", "8088"))


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def make_chime() -> bytes:
    """Generate a gentle two-tone chime (E5 -> C5) at 8000 Hz s16le mono."""
    chunks = []
    for freq, dur in [(659.25, 0.16), (523.25, 0.28)]:
        n = int(SAMPLE_RATE * dur)
        for i in range(n):
            env = min(1.0, i / 120.0) * math.exp(-3.5 * i / n)
            val = int(12000 * env * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE))
            chunks.append(struct.pack("<h", val))
    chunks.append(b"\x00" * (SAMPLE_RATE // 5 * 2))  # 200ms pause
    return b"".join(chunks)


CHIME_PCM = make_chime()


def synthesize_tts(text: str, chime: bool = True) -> bytes:
    p1 = subprocess.run(
        [PIPER_BIN, "--model", PIPER_MODEL, "--output_raw"],
        input=text.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    if p1.returncode != 0 or not p1.stdout:
        raise RuntimeError(f"piper failed ({p1.returncode}): {p1.stderr.decode(errors='replace')}")

    p2 = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "s16le", "-ar", "22050", "-ac", "1", "-i", "pipe:0",
            "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "pipe:1",
        ],
        input=p1.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    if p2.returncode != 0 or not p2.stdout:
        raise RuntimeError(f"ffmpeg resample failed: {p2.stderr.decode(errors='replace')}")

    pcm = (CHIME_PCM if chime else b"") + p2.stdout + (b"\x00" * (SAMPLE_RATE // 4 * 2))
    rem = len(pcm) % BYTES_PER_FRAME
    if rem:
        pcm += b"\x00" * (BYTES_PER_FRAME - rem)
    return pcm


class AudioStreamer:
    def __init__(self) -> None:
        self.pcm_lock = threading.Lock()
        self.pcm_queue: collections.deque[bytes] = collections.deque()
        self.tts_jobs: queue.Queue[tuple[str, bool]] = queue.Queue(maxsize=32)
        self.stop_event = threading.Event()
        self.proc = None

    def start(self) -> None:
        threading.Thread(target=self._tts_worker, daemon=True).start()
        threading.Thread(target=self._feed_loop, daemon=True).start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def enqueue(self, text: str, chime: bool = True) -> None:
        self.tts_jobs.put_nowait((text, chime))

    def _tts_worker(self) -> None:
        while not self.stop_event.is_set():
            try:
                text, chime = self.tts_jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                log(f"Synthesizing: {text!r} (chime={chime})")
                pcm = synthesize_tts(text, chime=chime)
                frames = [pcm[i:i + BYTES_PER_FRAME] for i in range(0, len(pcm), BYTES_PER_FRAME)]
                with self.pcm_lock:
                    self.pcm_queue.extend(frames)
                log(f"Queued {len(frames)} audio frames ({len(frames)*FRAME_MS/1000:.2f}s)")
            except Exception as exc:
                log(f"TTS error: {exc}")

    def _spawn_ffmpeg(self) -> subprocess.Popen:
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=1",
            "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p", "-g", "2", "-b:v", "50k",
            "-c:a", "pcm_mulaw", "-ar", str(SAMPLE_RATE), "-ac", "1",
            "-f", "rtsp", "-rtsp_transport", "tcp", RTSP_URL,
        ]
        log(f"Starting ffmpeg publisher -> {RTSP_URL}")
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, bufsize=0)

    def _feed_loop(self) -> None:
        while not self.stop_event.is_set():
            self.proc = self._spawn_ffmpeg()
            next_t = time.monotonic()
            try:
                while not self.stop_event.is_set():
                    if self.proc.poll() is not None:
                        log(f"ffmpeg exited with {self.proc.returncode}; restarting in 2s")
                        break
                    with self.pcm_lock:
                        frame = self.pcm_queue.popleft() if self.pcm_queue else SILENCE_FRAME
                    self.proc.stdin.write(frame)
                    next_t += FRAME_MS / 1000.0
                    sleep_s = next_t - time.monotonic()
                    if sleep_s > 0:
                        time.sleep(sleep_s)
                    elif sleep_s < -0.5:
                        next_t = time.monotonic()
            except BrokenPipeError:
                log("ffmpeg stdin broken pipe; restarting in 2s")
            except Exception as exc:
                log(f"Feed loop error: {exc}")
            finally:
                if self.proc and self.proc.poll() is None:
                    self.proc.terminate()
                self.stop_event.wait(2)


STREAMER = AudioStreamer()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/announce":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            text = str(data.get("text", "")).strip()
            chime = bool(data.get("chime", True))
            if not text:
                raise ValueError("empty text")
            STREAMER.enqueue(text, chime=chime)
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"queued"}')
        except Exception as exc:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8"))

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


def main() -> int:
    STREAMER.start()
    server = http.server.ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)

    def on_sig(signum, frame):
        log(f"Received signal {signum}, stopping...")
        STREAMER.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_sig)
    signal.signal(signal.SIGINT, on_sig)

    log(f"Listening for announcements on :{HTTP_PORT}/announce")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
