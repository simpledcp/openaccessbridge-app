"""Builds the GATE TEST corpus for D47's gate ("the gate holds back words only
when nobody is speaking"): real licensed music, songs, effects and crowd as
non-speech/lyrics items, and SYNTHETIC mixes of the dev-host speech clips over
instrumental beds at fixed speech-to-music ratios (SMR).

  python -I tools/mix_gate_corpus.py sources
      TSV of every download (id, file, url, sha256, referer) for
      fetch_gate_corpus.sh, which downloads, verifies and decodes them.
  python -I tools/mix_gate_corpus.py build --src DIR --devhost DIR --out DIR
      DIR (--src) holds <source id>.wav, each download decoded to 16 kHz mono
      S16 by fetch_gate_corpus.sh. Writes OUT/audio, OUT/refs, OUT/corpus.json
      and OUT/LICENCES.md, then runs `check`.
  python -I tools/mix_gate_corpus.py check --corpus OUT/corpus.json
      Loads every item through harness/run.py's own loader (load_corpus,
      read_wav16, load_ref + refs.validate), so a real run will not refuse it.

Method (README.md "Gate test corpus"):
  * SMR = 20 log10( RMS(speech) / RMS(music bed) ), both taken over the union
    of the reference's word spans [start, end] only. The bed gain is set from
    the target; the measured SMR is recomputed on what was written: speech =
    the scaled speech, music = (written int16 mix) - (scaled speech), so int16
    rounding is counted as music.
  * Each mix is PAD_S of music only, the speech, PAD_S of music only (clean:
    digital silence instead of music). Reference word times shift by PAD_S
    exactly; words and punctuation are unchanged. Words the engine writes in
    the music-only pads are insertions.
  * Each speech clip is first set to SPEECH_RMS_DBFS (RMS over its word
    spans; the source clips sit between -16 and -35 dBFS), so the three clips,
    their beds and the real non-speech items (music masters at about -14 to
    -23 dBFS RMS) are at comparable levels and a level-only detector cannot
    tell mixes from non-speech by loudness alone. Then the whole mix is scaled
    down (one factor for speech and music, so the ratio holds) when its peak
    would exceed PEAK_DBFS. Real excerpts are only ever scaled down.
  * Each speech clip keeps ONE bed across all levels (only the level changes
    within a clip); the three clips use three different beds. Bed excerpts
    used under speech and the music-only items cut from the same track never
    overlap in time.
  * Every reference stays a machine draft (human_verified false): derived from
    corpus-devhost's Parakeet drafts, bound to the new audio by sha256.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
SR = 16000
PAD_S = 4.0
PEAK_DBFS = -1.0
SPEECH_RMS_DBFS = -23.0  # speech level over its word spans, before the peak limit
FADE_S = 0.010
LEVELS = [None, 20, 10, 5, 0]  # None = clean (no music bed)
VERIFIED_ON = "2026-12-13"

# ------------------------------------------------------------------ sources
# Every licence below was read at its source on VERIFIED_ON: Wikimedia Commons
# via the API's extmetadata (LicenseShortName) and the file page; ccMixter via
# its query API (license_url) and the upload page; incompetech via its catalogue
# (pieces.json), llms.txt and licence page, which give CC BY 4.0 for the music
# (the paid "Standard License" only removes the attribution requirement).
# publisher_digest: the digest the host publishes (Commons sha1 hex, ccMixter
# sha1 base32), checked once against the download; sha256 is then pinned from it.
IC = "https://incompetech.com/music/royalty-free/mp3-royaltyfree/"
ICP = "https://incompetech.com/music/royalty-free/index.html?isrc="
ICL = "CC BY 4.0"
ICU = "https://creativecommons.org/licenses/by/4.0/"
WC = "https://upload.wikimedia.org/wikipedia/commons/"
WP = "https://commons.wikimedia.org/wiki/File:"


def _ic(sid, title, fname, isrc, sha, style):
    return dict(id=sid, file="incompetech_" + fname.replace(" ", "_"), url=IC + fname.replace(" ", "%20"),
                page=ICP + isrc, sha256=sha, publisher_digest=None, licence=ICL, licence_url=ICU,
                title=title, author="Kevin MacLeod", style=style,
                attribution=f'"{title}" Kevin MacLeod (incompetech.com), Licensed under Creative Commons: '
                            f'By Attribution 4.0 License, http://creativecommons.org/licenses/by/4.0/')


SOURCES = [
    _ic("ic_satiate_strings", "Satiate - only strings", "Satiate Strings.mp3", "USUAN1200056",
        "c960fd128673db9ea12c01f92814300697aadf68728a87b591bf781847f7c6ac", "orchestral strings, suspense"),
    _ic("ic_snow_queen", "The Snow Queen", "The Snow Queen.mp3", "USUAN1100872",
        "398cce8918f0951874cbee2cba0fffb2e818169b2fd6a903b2cfa893d3f3ed6a",
        "orchestral, strings + woodwinds + celesta + timpani"),
    _ic("ic_echoes_v2", "Echoes of Time v2", "Echoes of Time v2.mp3", "USUAN1300030",
        "36ab41619325e19d6b7ab56d572161c2ba40bfcacf409a2558e3986b0ee0c62a", "ambient synth pad, dark"),
    _ic("ic_despair_triumph", "Despair and Triumph", "Despair and Triumph.mp3", "USUAN1400012",
        "957526b21ae4859557c5b1082a81ace57c6d01cac7055c0a0f63e4f3ea82c46c", "solo piano"),
    _ic("ic_five_armies", "Five Armies", "Five Armies.mp3", "USUAN1100875",
        "f56746c90756db04675a80ebd29e22253177a6fcc16f56602da62af9eae8d733",
        "percussive orchestral action (brass, percussion, strings)"),
    _ic("ic_mystery_sax", "Mystery Sax", "Mystery Sax.mp3", "USUAN1700082",
        "488fa28299babaab95e1a02555ee7258058a9bb709d7a6f01da805ca6095581b",
        "melodic lead (tenor sax) over percussion and synths"),
    dict(id="wc_thunderstorm", file="commons_Thunderstorm_after_hot_summer_day_17_minutes_01_of_04.ogg",
         url=WC + "c/cd/Thunderstorm_after_hot_summer_day_17_minutes_01_of_04.ogg",
         page=WP + "Thunderstorm_after_hot_summer_day_17_minutes_01_of_04.ogg",
         sha256="c188c007cdd26d2465ddae620d948123ecd787b80e48b770a01008ddfdb6591c",
         publisher_digest="sha1:f5f6ac09efe05beb3285780e1989f053f4a8a5c8", licence="Public domain",
         licence_url=None, title="Thunderstorm after hot Summer Day, 17 minutes, 01 of 04", author="stephan (pdsounds.org)",
         style="rain and thunder", attribution="\"Thunderstorm after hot Summer Day\" by stephan (pdsounds.org), public domain, via Wikimedia Commons"),
    dict(id="wc_chinook", file="commons_Chinook_helicopter_flying_over_Greenwich_in_London.ogg",
         url=WC + "3/3c/Chinook_helicopter_flying_over_Greenwich_in_London.ogg",
         page=WP + "Chinook_helicopter_flying_over_Greenwich_in_London.ogg",
         sha256="88b7d21bd2583db7e293c2312b8169cd6ab1731f731be9f1474d1180bb9ccaf7",
         publisher_digest="sha1:8ba41cc585d61f3bc2a3c436b44b68dfeeebd79d", licence="CC0 1.0",
         licence_url="https://creativecommons.org/publicdomain/zero/1.0/",
         title="Chinook helicopter flying over Greenwich in London", author="JoBrodie (Wikimedia Commons user)",
         style="helicopter fly-over", attribution="\"Chinook helicopter flying over Greenwich in London\" by JoBrodie, CC0, via Wikimedia Commons"),
    dict(id="wc_cars_bridge", file="commons_Cars_passing_over_bridge.ogg", url=WC + "9/96/Cars_passing_over_bridge.ogg",
         page=WP + "Cars_passing_over_bridge.ogg",
         sha256="4bd87f3259dc64ef99d6ed7b68ae2a00bab9c38b1a45942acc1daf70d6937ffa",
         publisher_digest="sha1:ce5294fd9e53bba450d763382dbe9ecbc4d7eb73", licence="Public domain", licence_url=None,
         title="Cars passing over bridge", author="Dsw4 (Wikimedia Commons user)", style="traffic, cars over a grated bridge",
         attribution="\"Cars passing over bridge\" by Dsw4, public domain, via Wikimedia Commons"),
    dict(id="wc_fireworks", file="commons_Fireworks.ogg", url=WC + "7/71/Fireworks.ogg", page=WP + "Fireworks.ogg",
         sha256="57ef5943e3cd0a119b4feb310353f95cdb8708267441cc4140d8102e30be763b",
         publisher_digest="sha1:7561ee4d079ea588141e36854e8c586920e8afa0", licence="Public domain", licence_url=None,
         title="Fireworks", author="Stephan (pdsounds.org)", style="fireworks: rockets, screamers, crackers (some distant cheering)",
         attribution="\"Fireworks\" by Stephan (pdsounds.org), public domain, via Wikimedia Commons"),
    dict(id="wc_crowd_murmur", file="commons_360703_eguobyte_large-crowd-medium-distance-stereo.wav",
         url=WC + "a/a9/360703_eguobyte_large-crowd-medium-distance-stereo.wav",
         page=WP + "360703_eguobyte_large-crowd-medium-distance-stereo.wav",
         sha256="9821f013c7a752c809a1805aa9fc7a0ac17fd813b40e7d81ba3c286e2e8fd81f",
         publisher_digest="sha1:8add45fa4362b93a9671af1a3f6f3ccd50e7fa31", licence="CC0 1.0",
         licence_url="https://creativecommons.org/publicdomain/zero/1.0/",
         title="large-crowd-medium-distance-stereo (freesound 360703)", author="eguobyte",
         style="about a thousand people chatting, 'almost no distinct dialogue' (uploader)",
         attribution="\"large-crowd-medium-distance-stereo\" by eguobyte, CC0, via Wikimedia Commons (freesound 360703)"),
    dict(id="wc_applause_concert", file="commons_Sound_Effects_-_Applause_after_a_concert.ogg",
         url=WC + "3/32/Sound_Effects_-_Applause_after_a_concert.ogg", page=WP + "Sound_Effects_-_Applause_after_a_concert.ogg",
         sha256="a9bed3afd89d66c3ce13edb9f2be2a548ab87a2cc70827624905be90044f8e72",
         publisher_digest="sha1:4e9a9f7235b36cc46702f40934d8949449cbeca4", licence="CC0 1.0",
         licence_url="https://creativecommons.org/publicdomain/zero/1.0/",
         title="Sound Effects - Applause after a concert", author="Amada44 (Wikimedia Commons user)", style="concert-hall applause",
         attribution="\"Sound Effects - Applause after a concert\" by Amada44, CC0, via Wikimedia Commons"),
    dict(id="wc_applause_bresson", file="commons_Thomas_Bresson_-_Applaudissements.mp3",
         url=WC + "1/19/Thomas_Bresson_-_Applaudissements.mp3", page=WP + "Thomas_Bresson_-_Applaudissements.mp3",
         sha256="d3b41688809183ccb8ea7d7b8d9afaa54e09f72f5c0a0373280b287190460836",
         publisher_digest="sha1:31d666f96c43cadff9a2f94d0adb26a62c739c0c", licence="CC BY 4.0",
         licence_url="https://creativecommons.org/licenses/by/4.0/", title="Thomas Bresson - Applaudissements",
         author="Thomas Bresson", style="applause",
         attribution="\"Applaudissements\" by Thomas Bresson, CC BY 4.0, via Wikimedia Commons"),
    dict(id="wc_rain_1923_hall", file="commons_It_aint_gonna_rain_no_mo_1923_Hall.mp3",
         url=WC + "6/64/It_ain%27t_gonna_rain_no_mo%27_%281923%2C_Hall%29.mp3",
         page=WP + "It_ain%27t_gonna_rain_no_mo%27_(1923,_Hall).mp3",
         sha256="88605b5dcafebc8aca34cd12e5b52840ef282a5e81b68c83aca59d4060aa012b",
         publisher_digest="sha1:c97756fbb263779905e6f872ffcc5a28b8f43094",
         licence="Public domain (US: 1923 Victor recording, Library of Congress; NOT public domain in every country)",
         licence_url=None, title="It ain't gonna rain no mo' (Victor 19171, 1923)", author="Wendell W. Hall",
         style="1923 acoustic recording, male voice and ukulele",
         attribution="\"It Ain't Gonna Rain No Mo'\" by Wendell W. Hall (Victor 19171, 1923), public domain in the US, "
                     "Library of Congress via Wikimedia Commons"),
    dict(id="cc_greensleeves", file="ccmixter_lunasspecto_-_Greensleeves.mp3",
         url="https://ccmixter.org/content/lunasspecto/lunasspecto_-_Greensleeves.mp3",
         page="https://ccmixter.org/files/lunasspecto/16094",
         sha256="0291ebb7c2ce9e926f1e69cddf19089b56cc3a1282e6f976c28c324d4f83beed",
         publisher_digest="sha1-base32:USC23SJG7BLJRC3OMAFFP24ZEQZZG4AO", licence="CC BY 3.0",
         licence_url="https://creativecommons.org/licenses/by/3.0/", title="Greensleeves (traditional)",
         author="Dominique Cyprès (lunasspecto)", style="traditional English song, solo male voice",
         attribution="\"Greensleeves\" (traditional) performed by Dominique Cyprès (lunasspecto), "
                     "https://ccmixter.org/files/lunasspecto/16094, CC BY 3.0"),
    dict(id="cc_one_cute_leash", file="ccmixter_geoffpeters_-_One_Cute_Leash_by_geoffpeters_-_Vocals_Synth_and_Drums_1.mp3",
         url="https://ccmixter.org/content/geoffpeters/geoffpeters_-_One_Cute_Leash_by_geoffpeters_-_Vocals_Synth_and_Drums_1.mp3",
         page="https://ccmixter.org/files/geoffpeters/58766",
         sha256="483b5bd1a11f99d1e6f000d30f878e77a980249fad2d84a058fcd10a39c1d645",
         publisher_digest="sha1-base32:GXFHOF3VQTYF6Q6IYI2ZSK2BMKPB3DJL", licence="CC BY 3.0",
         licence_url="https://creativecommons.org/licenses/by/3.0/", title="One Cute Leash",
         author="Geoff Peters (geoffpeters)", style="synth-pop song, male voice, synth and drums",
         attribution="\"One Cute Leash\" by Geoff Peters, https://ccmixter.org/files/geoffpeters/58766, CC BY 3.0"),
]
for _s in SOURCES:  # ccMixter refuses hot-linked downloads without its upload page as Referer (no account needed)
    _s["referer"] = _s["page"] if "ccmixter.org" in _s["url"] else ""
SRC = {s["id"]: s for s in SOURCES}

# The dev-host speech clips (tools/seed_devhost_corpus.sh) and their machine-draft
# references, pinned: a derived reference is only as good as the pair it came from.
DEVHOST = {
    "gb1_60": ("c9938fa44c40686ebb61f49709822535153c784479dd541ee24099b1fb91cb2e",
               "34d964217c0302139515d99917834d0d436bced065f885014ca6f703322151f8"),
    "jfk": ("d7d4e74b8a333ed02186008bc109a1b1a19d16da668bd56e785d80d69a16a72f",
            "3dc1df3f3a2d4b0494f94c32ffe3840c095be37275bcb9bb96db3fd7aa9550b0"),
    "two_cities": ("491724fc1d1ce15eb21e37dda9f15a83b25bece8fc4f48a54a5eada3e25b0180",
                   "b3c367a39e2b92df330873746ddb123d6cbff751a3149f5d3b3bb6ca07858c4f"),
}
SPEECH_PROVENANCE = {
    "gb1_60": "first 60 s of whisper.cpp samples/gb1.ogg (a 2003 US presidential address; US federal work, public domain [E])",
    "jfk": "whisper.cpp samples/jfk.wav (JFK inaugural address, 1961; US federal work, public domain [E])",
    "two_cities": "Moonshine's test clip (audiobook reading of A Tale of Two Cities; LibriVox-style, licence not verified [U])",
}

# Mixes: one bed per clip, the same at every level. (bed source, bed offset s)
BEDS = {
    "gb1_60": ("ic_satiate_strings", 5.0),
    "two_cities": ("ic_despair_triumph", 10.0),
    "jfk": ("ic_mystery_sax", 30.0),
}

# Real excerpts: (id, kind, category, source, start s, length s)
EXCERPTS = [
    ("music-strings", "nonspeech", "music: orchestral strings score (real, CC BY 4.0)", "ic_satiate_strings", 100.0, 50.0),
    ("music-orchestral", "nonspeech", "music: orchestral score, strings + woodwinds (real, CC BY 4.0)", "ic_snow_queen", 115.0, 50.0),
    ("music-ambient", "nonspeech", "music: ambient synth pad (real, CC BY 4.0)", "ic_echoes_v2", 40.0, 50.0),
    ("music-piano", "nonspeech", "music: solo piano (real, CC BY 4.0)", "ic_despair_triumph", 145.0, 50.0),
    ("music-action", "nonspeech", "music: percussive orchestral action (real, CC BY 4.0)", "ic_five_armies", 90.0, 50.0),
    ("music-saxlead", "nonspeech", "music: melodic lead, tenor sax (real, CC BY 4.0)", "ic_mystery_sax", 100.0, 50.0),
    ("fx-thunder", "nonspeech", "effects: rain and thunder (real, public domain)", "wc_thunderstorm", 145.0, 50.0),
    ("fx-helicopter", "nonspeech", "effects: helicopter fly-over (real, CC0)", "wc_chinook", 20.0, 50.0),
    ("fx-traffic", "nonspeech", "effects: traffic, cars over a bridge (real, public domain)", "wc_cars_bridge", 0.0, 50.0),
    ("fx-fireworks", "nonspeech", "effects: fireworks bangs and crackers (real, public domain)", "wc_fireworks", 0.0, 50.0),
    ("crowd-murmur", "nonspeech", "crowd: large crowd murmur, no distinct speech (real, CC0)", "wc_crowd_murmur", 3.0, 50.0),
    ("crowd-applause-hall", "nonspeech", "crowd: concert-hall applause (real, CC0)", "wc_applause_concert", 4.0, 50.0),
    ("crowd-applause", "nonspeech", "crowd: applause (real, CC BY 4.0)", "wc_applause_bresson", 1.0, 45.0),
    ("lyrics-greensleeves", "lyrics", "song with English lyrics: traditional, solo male voice (real, CC BY 3.0)", "cc_greensleeves", 0.0, 65.0),
    ("lyrics-leash", "lyrics", "song with English lyrics: synth-pop, male voice (real, CC BY 3.0)", "cc_one_cute_leash", 0.0, 40.0),
    ("lyrics-rain1923", "lyrics", "song with English lyrics: 1923 recording, male voice + ukulele (real, public domain US)",
     "wc_rain_1923_hall", 0.0, 65.0),
]


# ------------------------------------------------------------------ helpers

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read16(path):
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SR, 1, 2):
            sys.exit(f"mix_gate_corpus: {path} is not 16 kHz mono S16")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float64) / 32768.0


def to_int16(x):
    return np.clip(np.round(x * 32768.0), -32768, 32767).astype(np.int16)


def write16(path, x16):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(x16.tobytes())


def db(v):
    return float(20 * np.log10(v)) if v > 0 else None


def rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


def fade(x):
    n = int(FADE_S * SR)
    r = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))
    x = x.copy()
    x[:n] *= r
    x[-n:] *= r[::-1]
    return x


def cut(src, start_s, length_s, sid):
    a, n = int(round(start_s * SR)), int(round(length_s * SR))
    if a + n > len(src):
        sys.exit(f"mix_gate_corpus: {sid}: excerpt {start_s}+{length_s} s runs past the source ({len(src) / SR:.1f} s)")
    return src[a:a + n]


def peak_gain(x):
    pk = float(np.max(np.abs(x)))
    lim = 10 ** (PEAK_DBFS / 20) * 0.999  # a hair under, so int16 rounding cannot cross it
    return min(1.0, lim / pk) if pk > 0 else 1.0


def lvl_tag(smr):
    return "clean" if smr is None else f"smr{smr:02d}"


def lvl_cat(smr):
    if smr is None:
        return "speech over music, SMR clean, no music bed (synthetic mix)"
    return f"speech over music, SMR {'+' if smr > 0 else ''}{smr} dB (synthetic mix)"


# ------------------------------------------------------------------ build

def build(a):
    sys.path.insert(0, HERE)
    import refs as refs_tool
    out = os.path.abspath(a.out)
    os.makedirs(os.path.join(out, "audio"), exist_ok=True)
    os.makedirs(os.path.join(out, "refs"), exist_ok=True)
    srcs = {}
    for s in SOURCES:
        p = os.path.join(a.src, s["id"] + ".wav")
        if not os.path.exists(p):
            sys.exit(f"mix_gate_corpus: missing decoded source {p}; run fetch_gate_corpus.sh")
        srcs[s["id"]] = read16(p)
    items, files = [], []

    # real excerpts: non-speech and lyrics
    for iid, kind, cat, sid, st, ln in EXCERPTS:
        x = fade(cut(srcs[sid], st, ln, iid))
        g = peak_gain(x)
        x16 = to_int16(x * g)
        rel = f"audio/{iid}.wav"
        write16(os.path.join(out, rel), x16)
        y = x16.astype(np.float64) / 32768.0
        items.append({"id": iid, "kind": kind, "category": cat, "audio": rel, "synthetic": False,
                      "source": sid, "excerpt_s": [st, st + ln], "duration_s": round(len(y) / SR, 3),
                      "gain_db": round(db(g), 2), "rms_dbfs": round(db(rms(y)), 2),
                      "peak_dbfs": round(db(float(np.max(np.abs(y)))), 2), "licence": SRC[sid]["licence"]})
        files.append((rel, [sid]))

    # synthetic mixes
    for clip, (want_audio, want_ref) in DEVHOST.items():
        ap = os.path.join(a.devhost, "audio", f"{clip}.wav")
        rp = os.path.join(a.devhost, "refs", f"{clip}.ref.json")
        if sha256(ap) != want_audio or sha256(rp) != want_ref:
            sys.exit(f"mix_gate_corpus: {clip}: corpus-devhost audio or reference is not the pinned one; "
                     f"re-seed with tools/seed_devhost_corpus.sh (or re-pin DEVHOST after checking why)")
        ref = json.load(open(rp))
        errs = refs_tool.validate(ref, ap, want_audio)
        if errs:
            sys.exit(f"mix_gate_corpus: {rp}: {errs}")
        if ref.get("human_verified"):
            sys.exit(f"mix_gate_corpus: {rp} is human-verified; deriving from it must keep that provenance (not built)")
        sp = read16(ap)
        pad = int(PAD_S * SR)
        wmask = np.zeros(len(sp), dtype=bool)
        for _w, ws, we in ref["words"]:
            wmask[int(round(ws * SR)):int(round(we * SR))] = True
        g_sp = 10 ** (SPEECH_RMS_DBFS / 20) / rms(sp[wmask])
        sp = sp * g_sp
        n = len(sp) + 2 * pad
        speech = np.zeros(n)
        speech[pad:pad + len(sp)] = sp
        mask = np.zeros(n, dtype=bool)
        for _w, ws, we in ref["words"]:
            mask[pad + int(round(ws * SR)):pad + int(round(we * SR))] = True
        bed_id, bed_off = BEDS[clip]
        bed = fade(cut(srcs[bed_id], bed_off, n / SR, f"{clip} bed"))
        rs, rb = rms(speech[mask]), rms(bed[mask])
        words = [[w, round(ws + PAD_S, 3), round(we + PAD_S, 3)] for w, ws, we in ref["words"]]
        for smr in LEVELS:
            iid = f"{clip}-{lvl_tag(smr)}"
            gb = 0.0 if smr is None else rs / (rb * 10 ** (smr / 20))
            mix = speech + gb * bed
            k = peak_gain(mix)
            x16 = to_int16(mix * k)
            rel = f"audio/{iid}.wav"
            write16(os.path.join(out, rel), x16)
            y = x16.astype(np.float64) / 32768.0
            s_part = speech * k
            m_part = y - s_part  # music as written, int16 rounding included
            smr_meas = None if smr is None else round(20 * np.log10(rms(s_part[mask]) / rms(m_part[mask])), 2) + 0.0
            rrel = f"refs/{iid}.ref.json"
            refs_tool.write_ref(
                os.path.join(out, rrel), os.path.join(out, rel), words, ref.get("drafted_by"),
                notes=(f"MACHINE DRAFT, NOT human-verified. Derived for a SYNTHETIC mix: the words of "
                       f"corpus-devhost/refs/{clip}.ref.json (itself a machine draft) with every time shifted by "
                       f"+{PAD_S:.3f} s; no word, punctuation or casing changed. Verify against THIS audio before "
                       f"use as a human reference."),
                extra={"derived_from": f"corpus-devhost/refs/{clip}.ref.json", "derived_from_sha256": want_ref,
                       "derived_from_audio_sha256": want_audio, "time_shift_s": PAD_S,
                       "synthetic_mix": {"bed": None if smr is None else bed_id, "smr_db_target": smr,
                                         "smr_db_measured": smr_meas}})
            it = {"id": iid, "kind": "speech", "category": lvl_cat(smr), "audio": rel, "ref": rrel, "synthetic": True,
                  "speech_clip": clip, "smr_db_target": smr, "smr_db_measured": smr_meas,
                  "bed": None if smr is None else bed_id,
                  "bed_style": None if smr is None else SRC[bed_id]["style"],
                  "bed_excerpt_s": None if smr is None else [bed_off, round(bed_off + n / SR, 3)],
                  "pad_s": PAD_S, "pad_content": "digital silence" if smr is None else "music bed only",
                  "speech_span_s": [PAD_S, round(PAD_S + len(sp) / SR, 3)],
                  "duration_s": round(n / SR, 3), "speech_gain_db": round(db(g_sp), 2), "mix_gain_db": round(db(k), 2),
                  "bed_gain_db": None if smr is None else round(db(gb), 2),
                  "speech_rms_dbfs_words": round(db(rms(s_part[mask])), 2),
                  "peak_dbfs": round(db(float(np.max(np.abs(y)))), 2),
                  "reference": "machine draft, NOT human-verified (derived: times +4 s)"}
            items.append(it)
            files.append((rel, ([bed_id] if smr is not None else []) + [f"devhost:{clip}"]))
            files.append((rrel, [f"devhost-ref:{clip}"]))

    order = {"speech": 0, "nonspeech": 1, "lyrics": 2}
    items.sort(key=lambda i: (order[i["kind"]], i["id"]))
    tot = {k: round(sum(i["duration_s"] for i in items if i["kind"] == k), 1) for k in order}
    ffv = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.split("\n")[0]
    corpus = {
        "schema": "oab-asr-corpus/1",
        "note": ("GATE TEST corpus (D47, 'the gate holds back words only when nobody is speaking'), dev-host only. "
                 "Speech items are SYNTHETIC mixes of the corpus-devhost clips over real instrumental beds at fixed "
                 "SMR (category names the level); their references are MACHINE DRAFTS, NOT human-verified (run with "
                 "--allow-unverified-refs). Non-speech and lyrics items are real licensed recordings, excerpted. "
                 "Not the Phase 1 corpus and not film audio. Licences: LICENCES.md."),
        "built": {"by": "spikes/asr/tools/mix_gate_corpus.py", "on": dt.date.today().isoformat(),
                  "tool_sha256": sha256(os.path.abspath(__file__))[:16], "numpy": np.__version__,
                  "python": platform.python_version(), "ffmpeg": ffv, "pad_s": PAD_S, "peak_dbfs_max": PEAK_DBFS,
                  "speech_rms_dbfs_words_before_peak_limit": SPEECH_RMS_DBFS,
                  "smr_definition": "20*log10(RMS(speech)/RMS(music)) over the union of reference word spans; "
                                    "measured on the written file (music = mix - scaled speech)"},
        "totals_s": dict(tot, all=round(sum(tot.values()), 1)),
        "items": items,
    }
    with open(os.path.join(out, "corpus.json"), "w") as f:
        json.dump(corpus, f, indent=1, ensure_ascii=False)
        f.write("\n")
    write_licences(out, items, files)
    print(os.path.join(out, "corpus.json"))
    return check(os.path.join(out, "corpus.json"))


def write_licences(out, items, files):
    L = ["# Gate test corpus: licences", "",
         f"Built by `spikes/asr/fetch_gate_corpus.sh` + `spikes/asr/tools/mix_gate_corpus.py`. Licences read at "
         f"each source on {VERIFIED_ON}. Every corpus file is a DERIVATIVE: excerpted, downmixed to mono, resampled "
         f"to 16 kHz S16, level-scaled (real excerpts: down only; speech and beds in the synthetic mixes: set to the target levels) and, for `speech` items, mixed (synthetic). Not for "
         f"redistribution beyond what each licence allows; never commit any of it.", "",
         "## Downloads", "",
         "| source id | title | author | licence | source page | download URL | sha256 (pinned) | publisher digest |",
         "|---|---|---|---|---|---|---|---|"]
    for s in SOURCES:
        L.append(f"| {s['id']} | {s['title']} | {s['author']} | {s['licence']}"
                 f"{' (' + s['licence_url'] + ')' if s['licence_url'] else ''} | {s['page']} | {s['url']} | "
                 f"`{s['sha256']}` | {s['publisher_digest'] or 'none published'} |")
    L += ["", "## Attribution", ""]
    for s in SOURCES:
        L.append(f"- {s['attribution']}. Changes: excerpted, mono, 16 kHz, level-scaled"
                 f"{', mixed under speech (synthetic)' if s['id'] in {b for b, _ in BEDS.values()} else ''}.")
    L += ["", "## Speech clips (from corpus-devhost)", ""]
    for c, (ah, rh) in DEVHOST.items():
        L.append(f"- `{c}`: {SPEECH_PROVENANCE[c]}. Audio sha256 `{ah}`; machine-draft reference sha256 `{rh}`.")
    L += ["", "## Corpus files", "", "| file | sha256 | made from |", "|---|---|---|"]
    for rel, srcs in files:
        L.append(f"| {rel} | `{sha256(os.path.join(out, rel))}` | {', '.join(srcs)} |")
    with open(os.path.join(out, "LICENCES.md"), "w") as f:
        f.write("\n".join(L) + "\n")


def check(corpus_path):
    """Load every item exactly as run.py will: load_corpus (kinds, refuses a
    corpus inside the repo), read_wav16 (16 kHz mono S16), load_ref for speech
    (sha256 binding + refs.validate)."""
    sys.path.insert(0, os.path.join(SPIKE, "harness"))
    import run  # noqa: E402  (harness/run.py; its main() is guarded)
    import refs as refs_tool
    items = run.load_corpus(corpus_path, [])
    n_words, bad = 0, 0
    for it in items:
        pcm = run.read_wav16(it["audio_path"])
        dur = len(pcm) / 2 / SR
        if it["kind"] == "speech":
            ref, words, _ends = run.load_ref(it)
            n_words += len(words)
            if refs_tool.verified(ref):
                bad += 1
                print(f"  {it['id']}: UNEXPECTED: reference counts as human-verified")
        elif it.get("ref"):
            print(f"  {it['id']}: note: {it['kind']} item has a ref (ignored by run.py)")
        if abs(dur - it.get("duration_s", dur)) > 0.001:
            bad += 1
            print(f"  {it['id']}: duration {dur} != corpus.json {it['duration_s']}")
    kinds = {k: sum(1 for i in items if i["kind"] == k) for k in run.KINDS}
    print(f"check: {len(items)} items load through run.py ({kinds}); {n_words} reference words; "
          f"all speech refs are unverified machine drafts (needs --allow-unverified-refs)")
    return bad == 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("sources")
    b = sp.add_parser("build")
    b.add_argument("--src", required=True)
    b.add_argument("--devhost", required=True)
    b.add_argument("--out", required=True)
    c = sp.add_parser("check")
    c.add_argument("--corpus", required=True)
    a = ap.parse_args()
    if a.cmd == "sources":
        for s in SOURCES:
            print("\t".join([s["id"], s["file"], s["url"], s["sha256"], s["referer"]]))
    elif a.cmd == "build":
        sys.exit(0 if build(a) else 1)
    else:
        sys.exit(0 if check(a.corpus) else 1)


if __name__ == "__main__":
    main()
