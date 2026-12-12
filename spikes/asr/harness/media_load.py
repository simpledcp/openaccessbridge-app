"""Concurrent media load for the ASR spike: N x gst-launch-1.0 opusenc
pipelines built exactly as internal/audio/encode/stream.go rtpPipelineArgs
builds them for the appliance (D25), fed real-time-paced S16LE on stdin, with
RTP read back on a loopback UDP socket bound first.

Mirrors (DefaultOpusParams + pipeline.DefaultSampleRate, mono HI lane):
  fdsrc fd=0 blocksize=960 ! rawaudioparse use-sink-caps=false format=pcm
  pcm-format=s16le sample-rate=48000 num-channels=1 ! audioconvert !
  opusenc bitrate=48000 frame-size=10 audio-type=restricted-lowdelay dtx=false
  inband-fec=true perfect-timestamp=true ! rtpopuspay !
  udpsink host=127.0.0.1 port=P sync=false async=false

What it does NOT generate: Pion SRTP fan-out to clients (D11 caps) and the
core's WebSocket fan-out. Those need the product running; see README.

Runs until SIGTERM/SIGINT (or --seconds), then writes one JSON object to --out:
per stream, blocks written, RTP packets received, encoder-path delay
(packet arrival - due time of the matching 10 ms block) p50/p99/max, the
pipeline's CPU core-seconds, and kept_realtime (every block came back as a
packet, p99 delay < 50 ms, no growth between first and last minute).

Pairing: each packet is matched to its block by its RTP timestamp (opusenc
frame-size=10, perfect-timestamp=true: 480 ticks per block at 48 kHz), not by
arrival order, so a lost packet does not shift every later delay.

Growth: compared over the first and last minute only when the run is long
enough (>= 3 min) for those windows not to overlap; otherwise reported as
null with growth_window "too short", never as "no growth".

Drops: this writer BLOCKS on the encoder's stdin, so it cannot drop a block
the way the appliance does. The appliance (internal/audio/encode/stream.go)
queues pcmQueueBlocks = 100 blocks (1 s) and drops beyond that, counted in
FramesDropped. So would_drop_blocks counts blocks this writer wrote more than
1 s after they were due: an EMULATION of the appliance's rule, not a reading of
its counter. The real counter is read by run.py --appliance-log.
"""
import argparse
import json
import math
import os
import signal
import socket
import subprocess
import threading
import time

import psutil

RATE, FRAME_MS = 48000, 10
BLOCK = RATE * FRAME_MS // 1000 * 2  # bytes per 10 ms mono S16LE block = 960
TICKS = RATE * FRAME_MS // 1000      # RTP timestamp ticks per block = 480
APPLIANCE_QUEUE_S = 100 * FRAME_MS / 1000.0  # encode.pcmQueueBlocks at 10 ms


def pipeline(port):
    return ["gst-launch-1.0", "-q",
            "fdsrc", "fd=0", f"blocksize={BLOCK}", "!",
            "rawaudioparse", "use-sink-caps=false", "format=pcm", "pcm-format=s16le",
            f"sample-rate={RATE}", "num-channels=1", "!",
            "audioconvert", "!",
            "opusenc", "bitrate=48000", f"frame-size={FRAME_MS}", "audio-type=restricted-lowdelay",
            "dtx=false", "inband-fec=true", "perfect-timestamp=true", "!",
            "rtpopuspay", "!",
            "udpsink", "host=127.0.0.1", f"port={port}", "sync=false", "async=false"]


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s), max(1, math.ceil(q * len(s)))) - 1]


class Stream:
    def __init__(self, idx, pcm48):
        self.idx = idx
        self.pcm = pcm48
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))  # bound before the port is handed out (D25)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.proc = subprocess.Popen(pipeline(self.port), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.ps = psutil.Process(self.proc.pid)
        self.write_t = []
        self.write_late = []
        self.recv = []  # (arrival, rtp timestamp)
        self.stop = threading.Event()

    def writer(self, t0):
        k, n = 0, len(self.pcm) // BLOCK
        while not self.stop.is_set():
            due = t0 + (k + 1) * FRAME_MS / 1000.0
            d = due - time.monotonic()
            if d > 0:
                time.sleep(d)
            off = (k % n) * BLOCK
            try:
                self.proc.stdin.write(self.pcm[off:off + BLOCK])
                self.proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                break
            self.write_t.append(due)
            self.write_late.append(time.monotonic() - due)
            k += 1

    def reader(self):
        while not self.stop.is_set():
            try:
                pkt = self.sock.recv(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            t = time.monotonic()
            if len(pkt) >= 12:
                self.recv.append((t, int.from_bytes(pkt[4:8], "big")))

    def cpu(self):
        try:
            c = self.ps.cpu_times()
            return c.user + c.system + c.children_user + c.children_system
        except psutil.Error:
            return None


def load_pcm48(path):
    """16 kHz mono S16LE WAV -> 48 kHz by sample repetition (content only has to
    keep the encoder busy the way speech+music would; fidelity is irrelevant)."""
    import wave
    import numpy as np
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            x = x[:: w.getnchannels()]
        rep = max(1, round(RATE / w.getframerate()))
    return np.repeat(x, rep).astype(np.int16).tobytes()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--streams", type=int, default=2)
    ap.add_argument("--source", required=True, help="16 kHz mono WAV used as the encoded signal (looped)")
    ap.add_argument("--seconds", type=float, default=0, help="0 = until SIGTERM")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ready-file", default="")
    a = ap.parse_args()

    pcm = load_pcm48(a.source)
    streams = [Stream(i, pcm) for i in range(a.streams)]
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    t0 = time.monotonic() + 0.1
    cpu0 = [s.cpu() for s in streams]
    ths = []
    for s in streams:
        for fn, args in ((s.writer, (t0,)), (s.reader, ())):
            th = threading.Thread(target=fn, args=args, daemon=True)
            th.start()
            ths.append(th)
    if a.ready_file:
        open(a.ready_file, "w").write(str(os.getpid()))
    done.wait(a.seconds if a.seconds > 0 else None)
    wall = time.monotonic() - t0
    cpu1 = [s.cpu() for s in streams]
    for s in streams:
        s.stop.set()
    time.sleep(0.6)
    res = {"pipeline": " ".join(pipeline(0)).replace("port=0", "port=<bound>"), "wall_s": round(wall, 2), "streams": []}
    ok_all = True
    for s, c0, c1 in zip(streams, cpu0, cpu1):
        # block index from the RTP timestamp (32-bit, may wrap). The first packet carries block 0
        # and is short by the encoder's lookahead (observed: the next one is +360 ticks, then +480
        # each), so the index is the number of block lengths since it, rounded UP.
        delays, seen = [], set()
        if s.recv:
            ts0 = s.recv[0][1]
            for t, ts in s.recv:
                k = -(-((ts - ts0) % (1 << 32)) // TICKS)
                if k < len(s.write_t) and k not in seen:
                    seen.add(k)
                    delays.append((k, t - s.write_t[k]))
        delays.sort()
        dl = [d for _k, d in delays]
        minute = int(60 / (FRAME_MS / 1000))
        if len(s.write_t) >= 3 * minute:
            first = pct([d for k, d in delays if k < minute], 0.5)
            last = pct([d for k, d in delays if k >= len(s.write_t) - minute], 0.5)
            growth = (last - first) if first is not None and last is not None else None
            gw = "first vs last minute"
        else:
            growth, gw = None, f"too short ({len(s.write_t) / 100:.0f} s < 180 s): not measured"
        missing = len(s.write_t) - len(seen)
        p99 = pct(dl, 0.99)
        would_drop = sum(1 for x in s.write_late if x > APPLIANCE_QUEUE_S)
        kept = missing <= 2 and p99 is not None and p99 < 0.050 and (growth is None or growth < 0.010) and would_drop == 0
        ok_all &= kept
        res["streams"].append({
            "blocks_written": len(s.write_t), "packets_received": len(s.recv), "blocks_matched": len(seen), "missing": missing,
            "enc_delay_ms_p50": round(pct(dl, 0.5) * 1000, 2) if dl else None,
            "enc_delay_ms_p99": round(p99 * 1000, 2) if p99 is not None else None,
            "enc_delay_ms_max": round(max(dl) * 1000, 2) if dl else None,
            "delay_growth_ms_first_to_last_minute": round(growth * 1000, 2) if growth is not None else None,
            "growth_window": gw,
            "write_late_ms_max": round(max(s.write_late) * 1000, 2) if s.write_late else None,
            "would_drop_blocks": would_drop,
            "cpu_core_s": round(c1 - c0, 3) if c0 is not None and c1 is not None else None,
            "kept_realtime": kept})
        try:
            s.proc.stdin.close()
        except Exception:
            pass
        s.proc.terminate()
        try:
            s.proc.wait(3)
        except subprocess.TimeoutExpired:
            s.proc.kill()
        s.sock.close()
    res["kept_realtime"] = ok_all
    res["cpu_core_s_per_s"] = round(sum(x["cpu_core_s"] or 0 for x in res["streams"]) / max(wall, 1e-9), 4)
    json.dump(res, open(a.out, "w"), indent=1)


if __name__ == "__main__":
    main()
