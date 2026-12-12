// whisper.cpp engine child for the ASR spike harness (same stdin/stdout
// protocol as sherpa_engine.py; see README.md "Engine protocol").
//
// Policy: FIXED NON-OVERLAPPING CHUNKS, VAD-GATED, APPEND-ONLY. Not
// LocalAgreement-2. Every --chunk-s seconds of received audio, Silero VAD
// (whisper.cpp's built-in ggml port) scores the chunk; if its maximum speech
// probability is >= --vad-th the chunk is transcribed with whisper_full() and
// emitted as one FINAL segment. Nothing is ever revised. Words that straddle a
// chunk boundary are cut, which costs accuracy; that is the price of the
// lowest-latency Whisper policy the research found, and why it is the baseline.
//
// Decoding: greedy, no context carry-over, single segment, no timestamps,
// English, temperature fallback OFF (a fallback re-decode is a latency spike),
// non-speech tokens suppressed. audio_ctx = 0 (full encoder window) unless
// --audio-ctx is given: trimming it is faster but makes tiny/base repeat words.
//
// Reads stdin in 10 ms blocks on the same thread that decodes, so while
// whisper_full() runs the pipe buffers audio - which is exactly the backlog a
// live feed would build, and the harness sees it as lag.
#include "whisper.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

static double now_s() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

static std::string jesc(const std::string &s) {
    std::string o;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c == '\n') o += "\\n";
        else if (c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o;
}

static const char *arg(int argc, char **argv, const char *k, const char *def) {
    for (int i = 1; i + 1 < argc; i++) if (!strcmp(argv[i], k)) return argv[i + 1];
    return def;
}

int main(int argc, char **argv) {
    const char *model = arg(argc, argv, "--model", nullptr);
    const char *vad_model = arg(argc, argv, "--vad", "");
    int threads = atoi(arg(argc, argv, "--threads", "2"));
    float chunk_s = atof(arg(argc, argv, "--chunk-s", "2.0"));
    float vad_th = atof(arg(argc, argv, "--vad-th", "0.5"));
    int audio_ctx = atoi(arg(argc, argv, "--audio-ctx", "0"));
    if (!model) { fprintf(stderr, "usage: whisper_engine --model M [--vad V] [--threads N] [--chunk-s S] [--vad-th T] [--audio-ctx N]\n"); return 2; }
    whisper_log_set([](enum ggml_log_level, const char *, void *) {}, nullptr);

    double t0 = now_s();
    auto cp = whisper_context_default_params();
    cp.use_gpu = false;
    whisper_context *ctx = whisper_init_from_file_with_params(model, cp);
    if (!ctx) { fprintf(stderr, "whisper_engine: cannot load %s\n", model); return 1; }
    whisper_vad_context *vctx = nullptr;
    if (*vad_model) {
        auto vp = whisper_vad_default_context_params();
        vp.n_threads = 1; vp.use_gpu = false;
        vctx = whisper_vad_init_from_file_with_params(vad_model, vp);
        if (!vctx) { fprintf(stderr, "whisper_engine: cannot load VAD %s\n", vad_model); return 1; }
    }
    auto p = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    p.n_threads = threads;
    p.no_context = true; p.single_segment = true; p.no_timestamps = true;
    p.print_progress = false; p.print_realtime = false; p.print_special = false; p.print_timestamps = false;
    p.language = "en"; p.temperature_inc = 0.0f; p.suppress_nst = true;
    p.audio_ctx = audio_ctx;

    const size_t n = (size_t)(chunk_s * 16000);
    std::vector<float> warm(n, 0.0f);
    whisper_full(ctx, p, warm.data(), (int)n);  // first call allocates; keep it off the first word
    if (vctx) whisper_vad_detect_speech(vctx, warm.data(), (int)n);
    printf("{\"ev\":\"ready\",\"load_s\":%.3f,\"revises\":false}\n", now_s() - t0);
    fflush(stdout);

    std::vector<float> buf; buf.reserve(n * 2);
    double decode_s = 0, vad_s = 0; int n_decode = 0, n_skipped = 0, seg = 0; size_t total = 0;
    int16_t blk[160];

    auto process = [&](const float *x, size_t len) {
        if (vctx) {
            double v0 = now_s();
            whisper_vad_detect_speech(vctx, x, (int)len);
            int np = whisper_vad_n_probs(vctx); float *pr = whisper_vad_probs(vctx);
            float mx = 0; for (int k = 0; k < np; k++) mx = std::max(mx, pr[k]);
            vad_s += now_s() - v0;
            if (mx < vad_th) { n_skipped++; return; }
        }
        double d0 = now_s();
        whisper_full(ctx, p, x, (int)len);
        decode_s += now_s() - d0; n_decode++;
        std::string text;
        for (int k = 0; k < whisper_full_n_segments(ctx); k++) text += whisper_full_get_segment_text(ctx, k);
        size_t a = text.find_first_not_of(' ');
        text = a == std::string::npos ? "" : text.substr(a);
        if (!text.empty()) {
            printf("{\"ev\":\"text\",\"seg\":%d,\"final\":true,\"text\":\"%s\"}\n", seg++, jesc(text).c_str());
            fflush(stdout);
        }
    };

    for (;;) {
        size_t got = fread(blk, 2, 160, stdin);
        if (got == 0) break;
        for (size_t i = 0; i < got; i++) buf.push_back(blk[i] / 32768.0f);
        total += got;
        if (buf.size() >= n) {
            process(buf.data(), n);
            buf.erase(buf.begin(), buf.begin() + n);
        }
    }
    if (buf.size() >= 16000 * 3 / 10) process(buf.data(), buf.size());  // tail >= 0.3 s
    printf("{\"ev\":\"stats\",\"audio_s\":%.3f,\"decode_s\":%.4f,\"vad_s\":%.4f,\"n_decode\":%d,\"n_vad_skipped\":%d,"
           "\"engine_compute_s\":%.4f,\"chunk_s\":%.2f,\"audio_ctx\":%d}\n",
           total / 16000.0, decode_s, vad_s, n_decode, n_skipped, decode_s + vad_s, chunk_s, audio_ctx);
    fflush(stdout);
    if (vctx) whisper_vad_free(vctx);
    whisper_free(ctx);
    return 0;
}
