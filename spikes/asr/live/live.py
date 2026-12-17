"""Live transcript test page (D47 spike, dev host only; see README.md "Live test").

Feeds one live audio feed to several engines at once and shows their text side
by side in a browser, with how far each runs behind. It answers "what does this
look like on our own film audio". It is NOT a Phase 1 measurement: there is no
reference here, so it reports no accuracy, and its lag rests on the engine's own
word times.

Nothing is stored: the text lives in this process's memory (the last KEEP
segments), and audio only passes through. Film dialogue is not ours to keep.
"""
import argparse
import collections
import http.server
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
import run as harness  # noqa: E402  (engine table and command lines only)

BLOCK = harness.BLOCK_BYTES          # 10 ms
KEEP = 60                            # segments kept per engine
LAG_WORDS = 300                      # words in the rolling lag figures
LABELS = {
    "zipformer-en-int8+punct-phase1": "Zipformer (first choice)",
    "zipformer-en-int8+punct-phase1+gate-vad": "Zipformer + speech gate",
    "nemotron-en-560": "Nemotron, as first tested",
    "nemotron-en-560-soft": "Nemotron, faster",
    "nemotron-en-1120-soft": "Nemotron, slower but hears more context",
}


def pct(xs, q):
    s = sorted(xs)
    return s[min(len(s) - 1, math.ceil(q * len(s)) - 1)] if s else None


class Engine:
    """One engine child, what it has written, and how late each word was."""

    def __init__(self, name, args):
        self.name, self.args = name, args
        self.lock = threading.Lock()
        self.version = 0
        self.q = queue.Queue(maxsize=3000)   # 30 s of audio
        self.start()

    def start(self):
        with self.lock:
            self.segs = collections.OrderedDict()
            self.state, self.words, self.dropped = "loading", 0, 0
            self.lags = collections.deque(maxlen=LAG_WORDS)
            self.blocks, self.at = 0, collections.deque(maxlen=6000)  # arrival time of each block, 60 s
            self.pending, self.counted = [], {}
            self.cpu0, self.t0 = None, None
        cmd, _ = harness.engine_cmd(self.name, self.args.threads, self.args)
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self.read, args=(self.p,), daemon=True).start()
        threading.Thread(target=self.feed, args=(self.p,), daemon=True).start()

    def offer(self, block, now):
        if self.state != "running":
            return
        try:
            self.q.put_nowait((block, now))
        except queue.Full:                  # too slow for real time: say so, never fall ever further behind
            self.dropped += 1

    def feed(self, p):
        while p.poll() is None:
            block, now = self.q.get()
            with self.lock:
                self.at.append(now)
                self.blocks += 1
            try:
                p.stdin.write(block)
            except (BrokenPipeError, ValueError):
                return

    def read(self, p):
        for line in iter(p.stdout.readline, b""):
            now = time.monotonic()
            e = json.loads(line)
            with self.lock:
                if e["ev"] == "ready":
                    self.state, self.t0, self.cpu0 = "running", now, self.cpu()
                elif e["ev"] == "text":
                    self.on_text(e, now)
                elif e["ev"] == "raw":
                    self.on_raw(e)
                self.version += 1
        p.wait()
        with self.lock:
            self.state = "stopped"
            self.version += 1

    def on_text(self, e, now):
        seg = self.segs.setdefault(e["seg"], {"text": "", "end": None})
        seg["text"] = e["text"]
        if e["final"]:
            seg["end"] = e.get("reason", "silence")
        n, seen = len(e["text"].split()), self.counted.get(e["seg"], 0)
        if n > seen:
            self.pending += [(e["seg"], i, now) for i in range(seen, n)]
            self.counted[e["seg"]] = n
            self.words += n - seen
        while len(self.segs) > KEEP:
            self.counted.pop(self.segs.popitem(last=False)[0], None)

    def on_raw(self, e):
        """The engine says when each word ended; the words just shown are dated by it."""
        ts = e.get("ts") or []
        for seg, i, shown in self.pending:
            if seg != e["seg"] or i >= len(ts):
                continue
            block = int(ts[i][1] * 100)
            oldest = self.blocks - len(self.at)
            if oldest <= block < self.blocks:
                self.lags.append(shown - self.at[block - oldest])
        self.pending = []

    def cpu(self):
        try:
            with open(f"/proc/{self.p.pid}/stat") as f:
                v = f.read().rsplit(")", 1)[1].split()
            return (int(v[11]) + int(v[12])) / os.sysconf("SC_CLK_TCK")
        except OSError:
            return None

    def view(self):
        with self.lock:
            cpu, up = self.cpu(), self.t0 and time.monotonic() - self.t0
            return {"name": self.name, "label": LABELS.get(self.name, self.name), "state": self.state,
                    "segs": [dict(s, id=i) for i, s in self.segs.items() if s["text"]], "words": self.words,
                    "lag_p50": pct(self.lags, .5), "lag_p95": pct(self.lags, .95), "lag_n": len(self.lags),
                    "queue_s": self.q.qsize() / 100, "dropped_s": self.dropped / 100,
                    "cores": (cpu - self.cpu0) / up if cpu and up and up > 2 else None}


class Feed:
    """The live audio: the tap, restarted when the app goes away, or a paced file."""

    def __init__(self, args, engines):
        self.args, self.engines = args, engines
        self.state, self.level, self.peak = "connecting", None, None
        self.acc = []
        threading.Thread(target=self.run, daemon=True).start()

    def push(self, block):
        now = time.monotonic()
        for e in self.engines:
            e.offer(block, now)
        self.acc.append(np.frombuffer(block, dtype="<i2"))
        if len(self.acc) == 30:
            x = np.concatenate(self.acc) / 32768.0
            self.acc = []
            self.level = 10 * math.log10(float(np.mean(x * x)) + 1e-10)
            self.peak = 20 * math.log10(float(np.max(np.abs(x))) + 1e-5)

    def run(self):
        if self.args.wav:
            return self.run_wav()
        while True:
            p = subprocess.Popen([self.args.tap, "-url", self.args.url, "-stream", self.args.stream],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
            err = collections.deque(maxlen=1)
            threading.Thread(target=lambda: [err.append(s.decode().strip()) for s in p.stderr], daemon=True).start()
            buf = b""
            while True:
                b = p.stdout.read(4096)
                if not b:
                    break
                self.state = "live"
                buf += b
                while len(buf) >= BLOCK:
                    self.push(buf[:BLOCK])
                    buf = buf[BLOCK:]
            p.wait()
            self.level = self.peak = None
            self.state = "no audio: " + (err[0] if err else "the tap stopped") + " (trying again)"
            time.sleep(3)

    def run_wav(self):
        with wave.open(self.args.wav) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                sys.exit("live.py: --wav must be 16 kHz mono S16")
            pcm = w.readframes(w.getnframes())
        while any(e.state == "loading" for e in self.engines):
            time.sleep(0.1)
        self.state, t0 = "test clip: " + os.path.basename(self.args.wav), time.monotonic()
        pcm += b"\0" * BLOCK * 300
        for i in range(len(pcm) // BLOCK):
            time.sleep(max(0, t0 + i / 100 - time.monotonic()))
            self.push(pcm[i * BLOCK:(i + 1) * BLOCK])
        self.state = "test clip finished"


def serve(args, feed, engines):
    page = open(os.path.join(HERE, "live.html"), "rb").read()

    def state():
        return {"feed": feed.state, "stream": args.stream, "level": feed.level, "peak": feed.peak,
                "engines": [e.view() for e in engines]}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, kind, body):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                return self.send("text/html; charset=utf-8", page)
            if self.path == "/state":
                return self.send("application/json", json.dumps(state()).encode())
            if self.path != "/events":
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last, sent = None, 0.0
            try:
                while True:
                    v = [e.version for e in engines]
                    if v != last or time.monotonic() - sent > 0.5:
                        self.wfile.write(b"data: " + json.dumps(state()).encode() + b"\n\n")
                        self.wfile.flush()
                        last, sent = v, time.monotonic()
                    time.sleep(0.03)
            except OSError:
                pass

    srv = http.server.ThreadingHTTPServer((args.bind, args.port), H)
    srv.daemon_threads = True
    print(f"live.py: http://{args.bind}:{args.port}/", flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="nemotron-en-560-soft,nemotron-en-1120-soft")
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--url", default="http://127.0.0.1:18080", help="the running app's patron address")
    ap.add_argument("--stream", default="HI")
    ap.add_argument("--tap", default=os.path.join(harness.CACHE, "bin", "hi-tap"), help="the built spikes/asr/live/tap")
    ap.add_argument("--wav", default="", help="play this 16 kHz mono file in real time instead of the live feed")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18100)
    args = ap.parse_args()
    args.rule1, args.rule2, args.rule3 = harness.ENDPOINT_RULES_S
    args.punct_mode = args.punct_opts = args.gate_opts = None
    args.cpus, args.raw_ts = "", True
    engines = [Engine(n, args) for n in args.engines.split(",")]
    serve(args, Feed(args, engines), engines)


if __name__ == "__main__":
    main()
