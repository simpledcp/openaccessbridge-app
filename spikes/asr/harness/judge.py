"""Phase 1 criterion 4, computed: the owner's accuracy rule (D47 item (e)) over
re-scored clips-mode rows. docs/research/asr-accuracy-threshold.md has the rule
and its reasons (decision line, Appendices D and E).

  python harness/judge.py template --corpus C.json --out RULE.json [--config ID=ENGINE[:THREADS]]...
  python harness/judge.py sha256 RULE.json
  python harness/judge.py judge --rule RULE.json --corpus C.json [--threads ID=N]... [--out-dir DIR] R.jsonl...
  python harness/judge.py template --rehearsal --corpus C.json --out RULE.json --source-field F --level-field F ...
  python harness/judge.py judge --rehearsal --rule RULE.json --corpus C.json --source-field F --level-field F R.jsonl...

The rule file (schema oab-asr-phase1-rule/1) is written once, before step 5
(the thread sweep), with `template`, filled in by a person (every "FILL IN" is
refused), and frozen by recording `sha256 RULE.json` in D47 item (e). It holds
Part 1 and Part 2 of the decision line: threshold_accuracy (T), alpha, the
judged run (declared in advance, Appendix E rule 8), the declared
configurations (each run.py engine preset with the gate, punctuation
and endpoint parameters its rows must carry, and its thread count, fixed or
"supplied": given here as --threads ID=N, the lowest count meeting criterion 2
in the sweep), the bootstrap (unit source, resamples, seed), the corpus (its
file's sha256, the minimum sources, the cap on reference words per source, the
music levels with their bands, the minimum sources per level, how a person
assigns a level), the guards (level floor gap, held-word cap), the required
host, the sha256 of every scoring module (rescore.SCORING_CODE) and the
num2words version, this file's own sha256, and who froze it and when.
k = the number of declared configurations, derived, never written.

The computation, per declared configuration, over its rows at its thread
count (one row per corpus speech item, scored by rescore.py):

  * Accuracy = 1 - WER, pooled: 1 - sum(sub + del + ins) / sum(ref_words).
  * Bound: bootstrap over whole SOURCES (a source = one film or title; every
    scene of it is one source). Sources are sorted by id; random.Random(seed)
    draws, for each of B resamples, S source indices with randrange(S) (S =
    number of sources), and the resample's accuracy is 1 - (sum of the drawn
    sources' errors) / (sum of their reference words), as an exact fraction.
    The same seed is used for every configuration. Confidence c = 1 - alpha/k,
    exact (fractions). Quantile rule, nearest rank on the B sorted resample
    accuracies a(1) <= ... <= a(B): the one-sided lower bound is
    a(ceil((1 - c) * B)) and the one-sided upper bound is a(ceil(c * B)),
    1-based (B = 10,000, k = 5: a(100) and a(9900)).
  * Bound verdict: PASS if lower >= T, FAIL if upper < T, else UNDECIDED.
    UNDECIDED is a no-go; there is no extension.
  * Guards: each music level's point accuracy (pooled over its items) >=
    T - level_floor_gap; for a configuration with a gate, the pooled
    gate_held_lost_share (sum gate_held_lost_words / sum ref_words) <= the
    cap. A configuration without a gate has no cap ("no gate").
  * Verdict: a failed guard makes it FAIL; a row that cannot count (below)
    turns a PASS into UNDECIDED (never PASS; a FAIL stays FAIL). Criterion 4
    is met if at least one declared configuration's verdict is PASS.

REFUSED (exit 2, "judge.py: REFUSING ...", nothing judged), because the inputs
are not the frozen, complete, declared run:

  * the rule file is not a valid oab-asr-phase1-rule/1 (a missing or
    ill-typed field, a FILL IN, duplicate configurations), or, outside
    --rehearsal, it is a rehearsal rule or it loosens D47's recorded rule
    (D47_RULE: T >= 95%, alpha <= 0.05, >= 10,000 resamples, >= 40 sources,
    three music levels, >= 12 sources per level, floor gap <= 5 points,
    held cap <= 1%, an N100 host);
  * this file, a scoring module on disk or num2words differ from the hashes
    and version the rule froze (the judge counts corpus words with
    metrics.norm_words, so it must be the frozen normalisation);
  * the corpus file's sha256 is not the rule's;
  * the corpus fails the rule: a speech item without a reference, source or
    music_level; a level that is not declared (or a corpus music_levels list
    that differs from the rule's); fewer sources than the minimum; a level
    with fewer sources than its minimum; a source over the word cap;
  * a row of a declared configuration (any thread count) is not re-scored by
    this rule's code: no stamp, a different scoring_code_sha256 or
    scoring_deps, NOT_RESCORED, no rescored_utc, or re-scored against
    another corpus (rescore_corpus_sha256);
  * such a row ran from another corpus file (corpus_sha256), or its source,
    music_level or ref_words disagree with the corpus, or its item is not a
    speech item of the corpus;
  * such a row is continuous (loops != 1, or several items): the rule
    cannot be computed from one error total over many items;
  * an item appears more than once for one configuration and thread count:
    every attempt is reported, none is picked; judge each complete attempt
    in its own invocation;
  * a declared configuration has rows at its judged thread count but not one
    for every corpus speech item (a configuration with none at all is "NOT
    RUN", not PASS, and still counts in k);
  * a "supplied" thread count is not given, or --threads names an unknown
    configuration or one whose count the rule fixed.

A row of a configuration that is not declared (another engine, or the same
preset with other parameters) is never judged; it is counted and listed.
Non-speech and lyrics rows are criterion 5's, and are only counted.

Rows that CANNOT COUNT (a PASS becomes UNDECIDED), each decided on what it
says about the accuracy figure or the conditions D47 requires:

  * not the required host (host.cpu without the rule's substring, or an
    NVIDIA GPU loaded when the rule says none): dev-host and GTX 1080 figures
    never count;
  * REFERENCE_NOT_HUMAN_VERIFIED, reference.human_verified not true, or a
    corpus reference that tools/refs.py verified() rejects;
  * no load block, or load.status not HELD (the LOAD_* flags are read through
    it): not shown to be under step 6's patron load;
  * a gated row with gate_held_lost_words missing: the held words cannot be
    counted against the cap;
  * INVALIDATING flags below, and any flag this file does not know (fail
    closed).

The other flags are about other criteria and are listed as notes (NOTED).
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import random
import re
import sys
import types
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SPIKE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(SPIKE, "tools"))
import metrics  # noqa: E402
import refs as refs_tool  # noqa: E402
import rescore  # noqa: E402  (SCORING_CODE and the stamp; imports run)

SCHEMA = "oab-asr-phase1-rule/1"
STAMP = "REHEARSAL - NOT A PHASE 1 RESULT"
FILL = "FILL IN"
VERDICTS = ("PASS", "FAIL", "UNDECIDED")

# D47 item (e) as the owner set it on 2026-12-14. Outside --rehearsal a rule may
# tighten any of these, never loosen one (changing them is the owner's, and a code change).
D47_RULE = {"threshold_accuracy_min": 0.95, "alpha_max": 0.05, "resamples_min": 10000, "min_sources_min": 40,
            "music_levels": 3, "min_sources_per_level_min": 12, "level_floor_gap_max": 0.05,
            "held_lost_share_max_max": 0.01, "host": "N100"}

# Flags that stop a row counting. Each says why the row is not the configuration's
# accuracy under the conditions D47 requires.
INVALIDATING = {
    "REFERENCE_NOT_HUMAN_VERIFIED": "scored against a reference no person verified (Appendix E rule 9)",
    "ENGINE_EXIT_NONZERO": "the engine did not exit cleanly, so its text may be cut short: not the configuration's output",
    "GPU_BUILD_IN_VENV": "a CUDA build of the engine's libraries, not the binary the N100 runs",
    "MODEL_NOT_IN_FETCH_LIST": "a model file fetch.sh never verified, so the model that scored is not shown",
    "GATE_ORDER_VIOLATION": "the gate broke its order contract, so the text scored is not the declared gate's",
    "GATE_PREFIX_VIOLATION": "the gate broke its append-only contract, so the text scored is not the declared gate's",
}
# Flags about other criteria; the final words, which accuracy scores, do not depend on them.
NOTED = {
    "HOST_CONTENDED": "expected under step 6 load (README.md step 6); criterion 2",
    "PACING_LATE": "the feed fell behind the wall clock; text depends on the samples, not their timing; criteria 1-2",
    "BACKLOG_AT_EOF": "the engine finished late; its late text is still scored; criterion 2",
    "MEDIA_LOAD_MISSED_REALTIME": "the --media-load stand-in fell behind; criterion 3",
    "MEDIA_ON_SEPARATE_CORES": "the --media-load stand-in could not contend for the engine's cores; criterion 3",
    "APPLIANCE_FRAMES_DROPPED": "criterion 3",
    "APPLIANCE_ENCODER_STOPPED": "criterion 3",
    "UNDECLARED_REVISIONS": "the display rewrote text an engine declared append-only; the final text is what is scored; criterion 1",
    "PREFIX_VIOLATION": "shown text was rewritten; the final text is what is scored; criterion 1",
    "STABLE_VIOLATION": "a token declared stable changed later; the final text is what is scored; criterion 1",
    "FROZEN_CONFLICT": "the punctuation policy met a frozen-token conflict; punctuation is reported apart from WER",
    "PUNCT_MISMATCH": "the punctuation model's words differed from the engine's; punctuation is reported apart from WER",
}
LOAD_FLAGS = ("LOAD_NOT_HELD", "LOAD_NOT_COVERED", "LOAD_REPORT_MISMATCH", "LOAD_TARGET_UNVERIFIED", "LOAD_REPORT_MISSING")
REFUSING_FLAGS = ("NOT_RESCORED",)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class Refuse(Exception):
    def __init__(self, problems):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def canon(x):
    """JSON-equal values compare equal (tuples, key order, int/float as JSON keeps them)."""
    return json.dumps(x, sort_keys=True)


def dec(x, nd=6):
    return None if x is None else round(float(x), nd)


def pct(x):
    return "-" if x is None else f"{float(x) * 100:.2f}%"


# ---------------------------------------------------------------- rule file

def has_fill(x):
    if isinstance(x, str):
        return x.startswith(FILL)
    if isinstance(x, dict):
        return any(has_fill(v) for v in x.values())
    if isinstance(x, list):
        return any(has_fill(v) for v in x)
    return False


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def rule_problems(rule, rehearsal):
    """Every reason the rule file cannot be used ([] = usable)."""
    p = []
    if not isinstance(rule, dict) or rule.get("schema") != SCHEMA:
        return [f"rule schema is {rule.get('schema') if isinstance(rule, dict) else type(rule).__name__!r}, not {SCHEMA}"]
    if has_fill(rule):
        p.append(f"the rule still has a {FILL!r} placeholder: fill every field before freezing it")
    purpose = rule.get("purpose")
    if purpose not in ("phase1", "rehearsal"):
        p.append("purpose must be 'phase1' or 'rehearsal'")
    elif purpose == "rehearsal" and not rehearsal:
        p.append("this is a rehearsal rule; a Phase 1 judgement needs a purpose 'phase1' rule frozen in D47")
    for k in ("frozen_by", "frozen_utc"):
        if not isinstance(rule.get(k), str) or not rule[k].strip():
            p.append(f"{k} must name who froze the rule and when")
    if not isinstance(rule.get("judged_run"), str) or not rule["judged_run"].strip():
        p.append("judged_run must say which run is judged, declared in advance (Appendix E rule 8)")
    if rule.get("mode") != "clips":
        p.append("mode must be 'clips' (continuous rows cannot be judged by this rule)")
    T, alpha = rule.get("threshold_accuracy"), rule.get("alpha")
    if not (_num(T) and 0 < T < 1):
        p.append("threshold_accuracy must be a fraction between 0 and 1 (0.95 = 95% word accuracy)")
    if not (_num(alpha) and 0 < alpha < 1):
        p.append("alpha must be between 0 and 1")
    cfgs = rule.get("configurations")
    if not isinstance(cfgs, list) or not cfgs:
        p.append("configurations must list at least one declared configuration")
        cfgs = []
    ids, keys = set(), set()
    for i, c in enumerate(cfgs):
        where = f"configurations[{i}]"
        if not isinstance(c, dict):
            p.append(f"{where} must be an object")
            continue
        if not isinstance(c.get("id"), str) or not _ID.match(c["id"]):
            p.append(f"{where}.id must be a short name of letters, digits, '.', '_' or '-'")
        elif c["id"] in ids:
            p.append(f"{where}.id {c['id']!r} is declared twice")
        ids.add(c.get("id"))
        if not isinstance(c.get("engine"), str) or not c["engine"]:
            p.append(f"{where}.engine must be a run.py engine preset")
        th = c.get("threads")
        if not ((_int(th) and th >= 1) or th == "supplied"):
            p.append(f"{where}.threads must be a thread count or 'supplied' (given as --threads ID=N)")
        for k in ("gate_params", "punct_params"):
            if k not in c or not (c[k] is None or isinstance(c[k], dict)):
                p.append(f"{where}.{k} must be present: an object, or null for none")
        if "endpoint_rules_s" not in c or not (c["endpoint_rules_s"] is None or
                                               (isinstance(c["endpoint_rules_s"], list) and all(_num(x) for x in c["endpoint_rules_s"]))):
            p.append(f"{where}.endpoint_rules_s must be present: a list of numbers, or null for an engine without them")
        key = config_key(c)
        if key in keys:
            p.append(f"{where} declares the same engine and parameters as an earlier configuration")
        keys.add(key)
    b = rule.get("bootstrap") or {}
    if b.get("unit") != "source":
        p.append("bootstrap.unit must be 'source' (whole films or titles, never words or scenes)")
    if not (_int(b.get("resamples")) and b["resamples"] >= 1):
        p.append("bootstrap.resamples must be a positive integer")
    if not _int(b.get("seed")):
        p.append("bootstrap.seed must be an integer")
    c = rule.get("corpus") or {}
    if not (isinstance(c.get("sha256"), str) and _HEX64.match(c["sha256"])):
        p.append("corpus.sha256 must be the corpus file's sha256 (64 hex digits)")
    for k in ("min_sources", "min_sources_per_level", "max_ref_words_per_source"):
        if not (_int(c.get(k)) and c[k] >= 1):
            p.append(f"corpus.{k} must be a positive integer")
    lv = c.get("music_levels")
    if not isinstance(lv, list) or not lv or not all(isinstance(x, dict) and isinstance(x.get("label"), str) and x["label"]
                                                     and isinstance(x.get("band"), str) and x["band"] for x in lv):
        p.append("corpus.music_levels must list each level as {label, band}")
    elif len({x["label"] for x in lv}) != len(lv):
        p.append("corpus.music_levels has a label twice")
    if not isinstance(c.get("level_assignment"), str) or not c["level_assignment"].strip():
        p.append("corpus.level_assignment must say how a person assigns a level to a scene, before scoring")
    g = rule.get("guards") or {}
    if not (_num(g.get("level_floor_gap")) and 0 <= g["level_floor_gap"] < 1):
        p.append("guards.level_floor_gap must be a fraction (0.05 = 5 points)")
    if not (_num(g.get("held_lost_share_max")) and 0 <= g["held_lost_share_max"] < 1):
        p.append("guards.held_lost_share_max must be a fraction (0.01 = 1%)")
    h = rule.get("host") or {}
    if not isinstance(h.get("cpu_model_contains"), str) or not h["cpu_model_contains"]:
        p.append("host.cpu_model_contains must name the required CPU (e.g. N100)")
    if not isinstance(h.get("no_nvidia_gpu"), bool):
        p.append("host.no_nvidia_gpu must be true or false")
    sc = rule.get("scoring_code_sha256")
    if not isinstance(sc, dict) or sorted(sc) != sorted(rescore.SCORING_CODE) or \
            not all(isinstance(v, str) and _HEX64.match(v) for v in sc.values()):
        p.append(f"scoring_code_sha256 must give the sha256 of exactly {', '.join(rescore.SCORING_CODE)}")
    if not isinstance(rule.get("scoring_deps"), dict) or "num2words" not in rule["scoring_deps"]:
        p.append("scoring_deps must give the num2words version")
    if not (isinstance(rule.get("judge_sha256"), str) and _HEX64.match(rule["judge_sha256"])):
        p.append("judge_sha256 must be harness/judge.py's sha256")
    if not p and not rehearsal:
        p += loosened(rule)
    return p


def loosened(rule):
    """Where a Phase 1 rule is looser than D47 (e) as the owner set it."""
    d, p = D47_RULE, []
    c, g = rule["corpus"], rule["guards"]
    if rule["threshold_accuracy"] < d["threshold_accuracy_min"]:
        p.append(f"threshold_accuracy {rule['threshold_accuracy']} is below D47's {d['threshold_accuracy_min']}")
    if rule["alpha"] > d["alpha_max"]:
        p.append(f"alpha {rule['alpha']} is above D47's {d['alpha_max']}")
    if rule["bootstrap"]["resamples"] < d["resamples_min"]:
        p.append(f"bootstrap.resamples {rule['bootstrap']['resamples']} is below D47's {d['resamples_min']}")
    if c["min_sources"] < d["min_sources_min"]:
        p.append(f"corpus.min_sources {c['min_sources']} is below D47's {d['min_sources_min']}")
    if len(c["music_levels"]) != d["music_levels"]:
        p.append(f"corpus.music_levels has {len(c['music_levels'])} levels; D47 has {d['music_levels']}")
    if c["min_sources_per_level"] < d["min_sources_per_level_min"]:
        p.append(f"corpus.min_sources_per_level {c['min_sources_per_level']} is below D47's {d['min_sources_per_level_min']}")
    if g["level_floor_gap"] > d["level_floor_gap_max"]:
        p.append(f"guards.level_floor_gap {g['level_floor_gap']} is above D47's {d['level_floor_gap_max']}")
    if g["held_lost_share_max"] > d["held_lost_share_max_max"]:
        p.append(f"guards.held_lost_share_max {g['held_lost_share_max']} is above D47's {d['held_lost_share_max_max']}")
    if d["host"] not in rule["host"]["cpu_model_contains"]:
        p.append(f"host.cpu_model_contains {rule['host']['cpu_model_contains']!r} is not D47's {d['host']} (Phase 1 runs on the N100)")
    return p


def config_key(c):
    """What makes rows one configuration: the preset and the parameters it ran with."""
    return (c.get("engine"), canon(c.get("gate_params")), canon(c.get("punct_params")), canon(c.get("endpoint_rules_s")))


def disk_state():
    """The hashes the judge checks against the rule, as they are on disk now."""
    return {"judge_sha256": sha256_file(os.path.abspath(__file__)), "scoring_code_sha256": rescore.scoring_code_sha256(),
            "scoring_deps": rescore.scoring_deps()}


# ---------------------------------------------------------------- corpus

def read_corpus(path, source_field="source", level_field="music_level"):
    """The corpus as the judge needs it: per speech item its source, level and
    normalised reference word count (metrics.norm_words, as run.load_ref
    counts them), and whether tools/refs.py calls its reference verified."""
    with open(path, "rb") as f:
        raw = f.read()
    c = json.loads(raw)
    base = os.path.dirname(os.path.abspath(path))

    def read_ref(rel):
        p = os.path.join(base, rel)
        with open(p, "rb") as f:
            b = f.read()
        return json.loads(b), hashlib.sha256(b).hexdigest()
    return corpus_view(c, hashlib.sha256(raw).hexdigest(), read_ref, source_field, level_field)


def corpus_view(c, sha, read_ref, source_field="source", level_field="music_level"):
    items, ref_shas = {}, []
    for it in c.get("items") or []:
        v = {"kind": it.get("kind"), "source": it.get(source_field), "music_level": it.get(level_field),
             "ref": it.get("ref"), "words": None, "verified": None, "ref_error": None}
        if v["kind"] == "speech" and it.get("ref"):
            try:
                ref, rsha = read_ref(it["ref"])
            except (OSError, ValueError) as e:
                v["ref_error"] = str(e)
                items[it["id"]] = v
                continue
            v["words"] = sum(len(metrics.norm_words(w)) for w, _s, _e in ref.get("words") or [])
            v["verified"] = refs_tool.verified(ref)
            ref_shas.append(f"{it['id']} {rsha}")
        items[it["id"]] = v
    digest = hashlib.sha256("\n".join(sorted(ref_shas)).encode()).hexdigest()
    return {"sha256": sha, "items": items, "music_levels": c.get("music_levels"), "references_sha256": digest,
            "fields": [source_field, level_field]}


def corpus_problems(cv, rule):
    rc = rule["corpus"]
    labels = [x["label"] for x in rc["music_levels"]]
    p = []
    speech = {i: v for i, v in sorted(cv["items"].items()) if v["kind"] == "speech"}
    sf, lf = cv["fields"]
    for i, v in speech.items():
        if not v["ref"]:
            p.append(f"corpus speech item {i} has no reference")
        elif v["ref_error"]:
            p.append(f"corpus speech item {i}: its reference cannot be read ({v['ref_error']})")
        if not isinstance(v["source"], str) or not v["source"]:
            p.append(f"corpus speech item {i} has no {sf}")
        if not isinstance(v["music_level"], str) or not v["music_level"]:
            p.append(f"corpus speech item {i} has no {lf}")
        elif v["music_level"] not in labels:
            p.append(f"corpus speech item {i}: {lf} {v['music_level']!r} is not a level the rule declares")
    if cv.get("music_levels") is not None and sorted(cv["music_levels"]) != sorted(labels):
        p.append(f"the corpus's music_levels {cv['music_levels']} are not the rule's {labels}")
    if p:
        return p
    sources = sorted({v["source"] for v in speech.values()})
    if len(sources) < rc["min_sources"]:
        p.append(f"the corpus has {len(sources)} sources; the rule needs at least {rc['min_sources']}")
    for lab in labels:
        n = len({v["source"] for v in speech.values() if v["music_level"] == lab})
        if n < rc["min_sources_per_level"]:
            p.append(f"music level {lab!r} has {n} sources; the rule needs at least {rc['min_sources_per_level']}")
    for s in sources:
        w = sum(v["words"] or 0 for v in speech.values() if v["source"] == s)
        if w > rc["max_ref_words_per_source"]:
            p.append(f"source {s!r} has {w} reference words, over the rule's cap of {rc['max_ref_words_per_source']}")
        if w == 0:
            p.append(f"source {s!r} has no reference words")
    return p


# ---------------------------------------------------------------- the bound

def bootstrap_bounds(units, conf, resamples, seed):
    """One-sided (lower, upper) accuracy bounds at confidence conf (a Fraction)
    from resampling units (a list of (errors, words), in a fixed order) with
    replacement; see the module docstring for the draw and the quantile rule."""
    n = len(units)
    rng = random.Random(seed)
    E = [e for e, _w in units]
    W = [w for _e, w in units]
    acc = []
    for _ in range(resamples):
        e = w = 0
        for _ in range(n):
            j = rng.randrange(n)
            e += E[j]
            w += W[j]
        acc.append(Fraction(w - e, w))
    acc.sort()
    lo_rank = max(1, math.ceil((1 - conf) * resamples))
    hi_rank = max(1, math.ceil(conf * resamples))
    return acc[lo_rank - 1], acc[hi_rank - 1], lo_rank, hi_rank


def bound_verdict(lo, hi, T):
    return "PASS" if lo >= T else ("FAIL" if hi < T else "UNDECIDED")


# ---------------------------------------------------------------- rows

def row_refusals(r, cv, rule, rehearsal, waived):
    """Why this row of a declared configuration cannot be judged at all (the caller names the row)."""
    p = []
    rc = rule["corpus"]
    if r.get("loops", 1) != 1 or len(r.get("items") or []) != 1:
        return [f"a continuous row ({len(r.get('items') or [])} items, loops {r.get('loops')}): only clips-mode "
                f"rows (one item, loops 1) can be judged"]
    item = r["items"][0]
    ci = cv["items"].get(item)
    if ci is None or ci["kind"] != "speech":
        p.append(f"item {item} is not a speech item of this corpus")
    for f in REFUSING_FLAGS:
        if f in (r.get("flags") or []):
            p.append(f"{f}: rescore.py could not re-score it (its transcript is missing)")
    if not r.get("rescored_utc") or not r.get("scoring_code_sha256"):
        p.append("not re-scored with a stamping rescore.py (no rescored_utc or scoring_code_sha256)")
    else:
        if canon(r["scoring_code_sha256"]) != canon(rule["scoring_code_sha256"]):
            diff = sorted(k for k in set(rule["scoring_code_sha256"]) | set(r["scoring_code_sha256"])
                          if rule["scoring_code_sha256"].get(k) != r["scoring_code_sha256"].get(k))
            p.append(f"re-scored by other scoring code than the rule froze ({', '.join(diff)})")
        if canon(r.get("scoring_deps")) != canon(rule["scoring_deps"]):
            p.append(f"re-scored with num2words {(r.get('scoring_deps') or {}).get('num2words')}, "
                     f"not the rule's {rule['scoring_deps'].get('num2words')}")
        if r.get("rescore_corpus_sha256") != rc["sha256"]:
            p.append(f"re-scored against another corpus file (rescore_corpus_sha256)")
    for k, want in (("corpus_sha256", rc["sha256"]), ("source", ci and ci["source"]), ("music_level", ci and ci["music_level"])):
        if k not in r:
            if rehearsal:
                waived.add(f"rows without {k} (they predate it) are judged on the corpus's value")
            else:
                p.append(f"no {k}: run by a run.py older than the Phase 1 corpus fields")
        elif r[k] != want and ci is not None:
            p.append(f"{k} {r[k]!r} is not the corpus's {want!r}")
    for k in ("sub", "del", "ins", "ref_words"):
        if not _int(r.get(k)) or r[k] < 0:
            p.append(f"{k} is missing")
    if ci is not None and _int(r.get("ref_words")) and ci["words"] is not None and r["ref_words"] != ci["words"]:
        p.append(f"ref_words {r['ref_words']} but the corpus reference has {ci['words']} words: "
                 f"scored against another reference")
    return p


def cannot_count(r, rule, ci, gated):
    """(reason, ...) this row cannot count toward a PASS; [] when it can."""
    out = []
    h = rule["host"]
    cpu = (r.get("host") or {}).get("cpu") or ""
    if h["cpu_model_contains"] not in cpu:
        out.append(f"not the required host: CPU {cpu or 'unrecorded'!r} lacks {h['cpu_model_contains']!r} "
                   f"(dev-host figures never count)")
    if h["no_nvidia_gpu"] and (r.get("host") or {}).get("nvidia_gpus_loaded"):
        out.append("an NVIDIA GPU was loaded on the host (GTX 1080 figures never count)")
    flags = r.get("flags") or []
    for f in sorted(flags):
        if f in LOAD_FLAGS or f in NOTED or f in REFUSING_FLAGS:
            continue
        out.append(f"{f}: {INVALIDATING.get(f, 'a flag this judge does not know (fail closed)')}")
    if (r.get("reference") or {}).get("human_verified") is not True and "REFERENCE_NOT_HUMAN_VERIFIED" not in flags:
        out.append("REFERENCE_NOT_HUMAN_VERIFIED: the row's reference block is not human-verified")
    if ci is not None and ci["verified"] is False:
        out.append("the corpus reference is not human-verified (tools/refs.py verified)")
    ld = r.get("load")
    if not ld:
        out.append("no patron-load check (rescore.py --load-report): not shown to be under step 6 load")
    elif ld.get("status") != "HELD":
        out.append(f"patron load {ld.get('status')} ({'/'.join(ld.get('problems') or []) or 'no reason'}): "
                   f"not shown to be under step 6 load")
    if gated and r.get("gate_held_lost_words") is None:
        out.append("gated row without gate_held_lost_words: its held words cannot be counted against the cap")
    return out


# ---------------------------------------------------------------- the judgement

def evaluate(rule, rule_sha, cv, rows, threads_arg=None, rehearsal=False, disk=None, inputs=None):
    """The judgement as one dict (written as JSON, rendered as markdown).
    rows: [(where, row)] in input order. Raises Refuse."""
    threads_arg = dict(threads_arg or {})
    p = rule_problems(rule, rehearsal)
    if p:
        raise Refuse(["rule file: " + x for x in p])
    disk = disk if disk is not None else disk_state()
    if disk["judge_sha256"] != rule["judge_sha256"]:
        p.append(f"harness/judge.py on disk is {disk['judge_sha256'][:16]}, not the {rule['judge_sha256'][:16]} the rule froze")
    for rel in sorted(rule["scoring_code_sha256"]):
        if disk["scoring_code_sha256"].get(rel) != rule["scoring_code_sha256"][rel]:
            p.append(f"{rel} on disk is not the code the rule froze (the judge counts words with it)")
    if canon(disk["scoring_deps"]) != canon(rule["scoring_deps"]):
        p.append(f"num2words {disk['scoring_deps'].get('num2words')} is installed, not the rule's {rule['scoring_deps'].get('num2words')}")
    if cv["sha256"] != rule["corpus"]["sha256"]:
        p.append(f"the corpus file is {cv['sha256'][:16]}, not the {rule['corpus']['sha256'][:16]} the rule froze")
    if p:
        raise Refuse(p)
    p = corpus_problems(cv, rule)
    if p:
        raise Refuse(["corpus fails the rule: " + x for x in p])

    cfgs = rule["configurations"]
    k = len(cfgs)
    by_id = {c["id"]: c for c in cfgs}
    for cid in sorted(threads_arg):
        if cid not in by_id:
            p.append(f"--threads {cid}=...: no declared configuration is called {cid!r}")
        elif by_id[cid]["threads"] != "supplied":
            p.append(f"--threads {cid}=...: the rule fixed its thread count at {by_id[cid]['threads']}")
    judged_threads = {}
    for c in cfgs:
        if c["threads"] == "supplied":
            if c["id"] not in threads_arg:
                p.append(f"configuration {c['id']}: its thread count is supplied at judge time: give --threads {c['id']}=N "
                         f"(the lowest count meeting criterion 2 in the step 5 sweep)")
            judged_threads[c["id"]] = threads_arg.get(c["id"])
        else:
            judged_threads[c["id"]] = c["threads"]
    if p:
        raise Refuse(p)

    by_key = {config_key(c): c for c in cfgs}
    mine = {c["id"]: [] for c in cfgs}
    ignored, waived, bad = {}, set(), {}
    for where, r in rows:
        if r.get("kind") != "speech":
            key = f"{r.get('kind')} rows (criterion 5, not judged here)"
            ignored[key] = ignored.get(key, 0) + 1
            continue
        c = by_key.get(config_key(r))
        if c is None:
            gp = r.get("gate_params")
            what = f"{r.get('engine')}" + (f" gate {canon(gp)}" if gp else "")
            if any(cc["engine"] == r.get("engine") for cc in cfgs):
                what += " (a declared engine with other parameters)"
            key = f"speech rows of an undeclared configuration: {what}"
            ignored[key] = ignored.get(key, 0) + 1
            continue
        for x in row_refusals(r, cv, rule, rehearsal, waived):
            bad.setdefault(x, []).append(where)
        mine[c["id"]].append((where, r))
    for x, ws in bad.items():
        p.append(f"{x} ({len(ws)} row(s): {', '.join(ws[:3])}{' ...' if len(ws) > 3 else ''})")
    if p:
        raise Refuse(p)
    speech_ids = sorted(i for i, v in cv["items"].items() if v["kind"] == "speech")
    for cid in sorted(mine):
        seen = {}
        for where, r in mine[cid]:
            seen.setdefault((r["threads"], r["items"][0]), []).append(where)
        for (th, item), ws in sorted(seen.items()):
            if len(ws) > 1:
                p.append(f"configuration {cid}, {th} threads: item {item} appears {len(ws)} times ({', '.join(ws)}): "
                         f"report every attempt, judge each complete attempt on its own")
        at = {r["items"][0] for _w, r in mine[cid] if r["threads"] == judged_threads[cid]}
        if at and set(speech_ids) - at:
            miss = sorted(set(speech_ids) - at)
            p.append(f"configuration {cid}, {judged_threads[cid]} threads: {len(miss)} corpus speech item(s) have no row "
                     f"({', '.join(miss[:5])}{' ...' if len(miss) > 5 else ''}): an incomplete run cannot be judged")
    if p:
        raise Refuse(p)

    T = Fraction(str(rule["threshold_accuracy"]))
    conf = 1 - Fraction(str(rule["alpha"])) / k
    out_cfgs = [judge_config(c, judged_threads[c["id"]], mine[c["id"]], cv, rule, T, conf) for c in cfgs]
    met = (not rehearsal) and any(c["verdict"] == "PASS" for c in out_cfgs)
    res = {
        "schema": "oab-asr-phase1-judgement/1",
        "rehearsal": rehearsal, "stamp": STAMP if rehearsal else None,
        "rule": {"sha256": rule_sha, "purpose": rule["purpose"], "frozen_by": rule["frozen_by"], "frozen_utc": rule["frozen_utc"],
                 "judged_run": rule["judged_run"],
                 "threshold_accuracy": rule["threshold_accuracy"], "alpha": rule["alpha"], "k": k,
                 "confidence": f"{conf.numerator}/{conf.denominator}", "confidence_decimal": dec(conf),
                 "bootstrap": rule["bootstrap"], "guards": rule["guards"], "host": rule["host"],
                 "quantile": "nearest rank on the sorted resample accuracies: lower a(ceil((1-c)B)), upper a(ceil(cB)), 1-based"},
        "checked": {"corpus_sha256": cv["sha256"], "scoring_code_sha256": rule["scoring_code_sha256"],
                    "scoring_deps": rule["scoring_deps"], "judge_sha256": rule["judge_sha256"],
                    "references_sha256": cv["references_sha256"],
                    "note": "every judged row's stamp, the scoring code and judge on disk, and the corpus file equal the rule's"},
        "corpus": corpus_summary(cv, rule),
        "inputs": inputs or [],
        "ignored_rows": dict(sorted(ignored.items())),
        "rehearsal_waivers": sorted(waived),
        "configurations": out_cfgs,
        "criterion_4": ("NOT ASSESSED: " + STAMP) if rehearsal else ("MET" if met else "NOT MET"),
    }
    if rehearsal:
        for c in out_cfgs:
            c["stamp"] = STAMP
    return res


def corpus_summary(cv, rule):
    speech = [v for v in cv["items"].values() if v["kind"] == "speech"]
    lv = []
    for x in rule["corpus"]["music_levels"]:
        its = [v for v in speech if v["music_level"] == x["label"]]
        lv.append({"label": x["label"], "band": x["band"], "items": len(its), "sources": len({v["source"] for v in its}),
                   "ref_words": sum(v["words"] for v in its)})
    per_src = {}
    for v in speech:
        per_src[v["source"]] = per_src.get(v["source"], 0) + v["words"]
    return {"speech_items": len(speech), "sources": len(per_src), "ref_words": sum(per_src.values()),
            "max_ref_words_per_source": max(per_src.values()) if per_src else 0,
            "unverified_references": sum(1 for v in speech if not v["verified"]), "levels": lv,
            "rule": {k: rule["corpus"][k] for k in ("min_sources", "min_sources_per_level", "max_ref_words_per_source",
                                                    "level_assignment")}}


def judge_config(c, threads, rows, cv, rule, T, conf):
    gated = c["gate_params"] is not None
    out = {"id": c["id"], "engine": c["engine"], "gate_params": c["gate_params"], "gated": gated,
           "threads": threads, "threads_from": "rule" if c["threads"] != "supplied" else "--threads (supplied at judge time)"}
    # every thread count in the files, for the record (only the judged one is judged)
    counts = {}
    for _w, r in rows:
        x = counts.setdefault(r["threads"], {"rows": 0, "errors": 0, "ref_words": 0, "cpu": [], "rtf": []})
        x["rows"] += 1
        x["errors"] += r["sub"] + r["del"] + r["ins"]
        x["ref_words"] += r["ref_words"]
        if r.get("cpu_core_s_per_audio_s") is not None:
            x["cpu"].append(r["cpu_core_s_per_audio_s"])
        if r.get("rtf") is not None:
            x["rtf"].append(r["rtf"])
    out["thread_counts"] = [{"threads": t, "judged": t == threads, "rows": x["rows"], "errors": x["errors"],
                             "ref_words": x["ref_words"],
                             "accuracy": dec(1 - Fraction(x["errors"], x["ref_words"])) if x["ref_words"] else None,
                             "cpu_core_s_per_audio_s_max": max(x["cpu"]) if x["cpu"] else None,
                             "rtf_max": max(x["rtf"]) if x["rtf"] else None}
                            for t, x in sorted(counts.items())]
    jr = sorted((r for _w, r in rows if r["threads"] == threads), key=lambda r: r["items"][0])
    if not jr:
        out.update(verdict="NOT RUN", bound_verdict=None, reasons=[f"no rows at {threads} threads in the judged files"],
                   notes=[])
        return out
    src = {}
    levels = {x["label"]: [0, 0, set()] for x in rule["corpus"]["music_levels"]}
    sub = dele = ins = held = 0
    invalid, notes, held_missing = {}, {}, False
    for r in jr:
        ci = cv["items"][r["items"][0]]
        e = r["sub"] + r["del"] + r["ins"]
        s = src.setdefault(ci["source"], [0, 0])
        s[0] += e
        s[1] += r["ref_words"]
        lv = levels[ci["music_level"]]
        lv[0] += e
        lv[1] += r["ref_words"]
        lv[2].add(ci["source"])
        sub, dele, ins = sub + r["sub"], dele + r["del"], ins + r["ins"]
        if gated:
            if r.get("gate_held_lost_words") is None:
                held_missing = True
            else:
                held += r["gate_held_lost_words"]
        for why in cannot_count(r, rule, ci, gated):
            invalid[why] = invalid.get(why, 0) + 1
        for f in sorted(set(r.get("flags") or []) & set(NOTED)):
            notes[f"{f}: {NOTED[f]}"] = notes.get(f"{f}: {NOTED[f]}", 0) + 1
    E = sub + dele + ins
    N = sum(w for _e, w in src.values())
    acc = 1 - Fraction(E, N)
    units = [tuple(src[s]) for s in sorted(src)]
    b = rule["bootstrap"]
    lo, hi, lo_rank, hi_rank = bootstrap_bounds(units, conf, b["resamples"], b["seed"])
    bv = bound_verdict(lo, hi, T)
    reasons = []
    if bv == "FAIL":
        reasons.append(f"bound: the one-sided upper bound {pct(hi)} is below T {pct(T)}")
    elif bv == "UNDECIDED":
        reasons.append(f"bound: UNDECIDED, the one-sided lower bound {pct(lo)} is below T {pct(T)} and the upper bound "
                       f"{pct(hi)} is not (a no-go; no extension)")
    floor = T - Fraction(str(rule["guards"]["level_floor_gap"]))
    lv_out, guard_fail = [], []
    for x in rule["corpus"]["music_levels"]:
        le, lw, ls = levels[x["label"]]
        pa = 1 - Fraction(le, lw) if lw else None
        ok = pa is not None and pa >= floor
        lv_out.append({"label": x["label"], "errors": le, "ref_words": lw, "sources": len(ls), "accuracy": dec(pa),
                       "floor": dec(floor), "ok": ok})
        if not ok:
            guard_fail.append(f"level floor: music level {x['label']!r} at {pct(pa)} is below the floor {pct(floor)}")
    cap = Fraction(str(rule["guards"]["held_lost_share_max"]))
    if gated:
        share = Fraction(held, N)
        held_out = {"gate": True, "held_lost_words": held, "ref_words": N, "share": dec(share), "cap": dec(cap),
                    "ok": (share <= cap) and not held_missing, "uncounted_rows": held_missing}
        if share > cap:
            guard_fail.append(f"held cap: gate_held_lost_share {pct(share)} is over the cap {pct(cap)}")
    else:
        held_out = {"gate": False, "note": "no gate", "cap": dec(cap), "ok": True}
    verdict = bv
    if guard_fail:
        verdict = "FAIL"
    inv = [f"{why} ({n} of {len(jr)} rows)" for why, n in sorted(invalid.items())]
    if inv and verdict == "PASS":
        verdict = "UNDECIDED"
    out.update({
        "rows": len(jr), "sources": len(src), "ref_words": N, "sub": sub, "del": dele, "ins": ins, "errors": E,
        "wer": dec(Fraction(E, N)), "accuracy": dec(acc),
        "lower": dec(lo), "upper": dec(hi), "lower_rank": lo_rank, "upper_rank": hi_rank,
        "bound_verdict": bv, "levels": lv_out, "held": held_out,
        "reasons": reasons + guard_fail + [f"cannot count: {x}" for x in inv],
        "notes": [f"{why} ({n} of {len(jr)} rows)" for why, n in sorted(notes.items())],
        "verdict": verdict,
    })
    return out


# ---------------------------------------------------------------- output

def render(res):
    """The judgement as markdown lines (every line stamped in a rehearsal)."""
    rl, ck, co = res["rule"], res["checked"], res["corpus"]
    L = [f"## Phase 1 criterion 4: word accuracy (D47 item (e))", ""]
    if res["rehearsal"]:
        L += [f"**{STAMP}.** Run on data that is not the Phase 1 corpus, run or host; it exercises the judge and "
              f"decides nothing.", ""]
    L += [f"Criterion 4: **{res['criterion_4']}** (met if at least one declared configuration is PASS on every part).", "",
          f"Rule sha256 `{rl['sha256']}` ({rl['purpose']}, frozen by {rl['frozen_by']}, {rl['frozen_utc']}). "
          f"Judged run: {rl['judged_run']}. "
          f"T = {pct(rl['threshold_accuracy'])} word accuracy (1 - WER, pooled). k = {rl['k']} declared, so each is "
          f"judged at a one-sided {rl['confidence_decimal'] * 100:g}% bound ({rl['confidence']}): bootstrap over whole "
          f"sources, {rl['bootstrap']['resamples']} resamples, seed {rl['bootstrap']['seed']}; quantile: {rl['quantile']}. "
          f"Guards: each level >= T - {rl['guards']['level_floor_gap'] * 100:g} points; held reference words <= "
          f"{rl['guards']['held_lost_share_max'] * 100:g}% if gated. Host: CPU contains {rl['host']['cpu_model_contains']!r}"
          f"{', no NVIDIA GPU' if rl['host']['no_nvidia_gpu'] else ''}.", "",
          f"Checked equal to the rule: corpus `{ck['corpus_sha256']}`; judge `{ck['judge_sha256']}`; num2words "
          f"{ck['scoring_deps'].get('num2words')}; scoring code " +
          ", ".join(f"{k} `{v[:16]}`" for k, v in sorted(ck["scoring_code_sha256"].items())) +
          f". References counted: `{ck['references_sha256'][:16]}` (sha256 of every reference file's sha256).", "",
          f"Corpus: {co['speech_items']} speech items, {co['sources']} sources (rule: >= {co['rule']['min_sources']}), "
          f"{co['ref_words']} reference words, at most {co['max_ref_words_per_source']} per source (cap "
          f"{co['rule']['max_ref_words_per_source']}), {co['unverified_references']} reference(s) not human-verified. "
          f"Levels assigned: {co['rule']['level_assignment']}", "",
          "| level | band | items | sources (rule >= " + str(co["rule"]["min_sources_per_level"]) + ") | reference words |",
          "|---|---|---|---|---|"]
    for x in co["levels"]:
        L.append(f"| {x['label']} | {x['band']} | {x['items']} | {x['sources']} | {x['ref_words']} |")
    L += ["", "Inputs: " + "; ".join(f"{i['file']} `{i['sha256'][:16]}` ({i['rows']} rows)" for i in res["inputs"]) + "."]
    if res["ignored_rows"]:
        L.append("Not judged: " + "; ".join(f"{n} {k}" for k, n in res["ignored_rows"].items()) + ".")
    for w in res["rehearsal_waivers"]:
        L.append(f"Rehearsal waiver: {w}.")
    L += ["", "| configuration | engine | threads | rows | sources | errors / words | WER | accuracy | lower | upper | bound | "
              "held lost (cap) | verdict |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in res["configurations"]:
        if c["verdict"] == "NOT RUN":
            L.append(f"| {c['id']} | {c['engine']} | {c['threads']} | 0 | - | - | - | - | - | - | - | - | NOT RUN |")
            continue
        h = c["held"]
        hs = f"{pct(h['share'])} ({pct(h['cap'])})" if h["gate"] else "no gate"
        L.append(f"| {c['id']} | {c['engine']} | {c['threads']} | {c['rows']} | {c['sources']} | {c['errors']} / {c['ref_words']} | "
                 f"{pct(c['wer'])} | {pct(c['accuracy'])} | {pct(c['lower'])} | {pct(c['upper'])} | {c['bound_verdict']} | "
                 f"{hs} | **{c['verdict']}** |")
    for c in res["configurations"]:
        L += ["", f"### {c['id']}: {c['verdict']}", ""]
        L.append(f"Engine {c['engine']}, {c['threads']} threads ({c['threads_from']})"
                 + (f", gate {canon(c['gate_params'])}" if c["gated"] else ", no gate") + ".")
        if c.get("levels"):
            L += ["", "| music level | sources | errors / words | accuracy | floor | ok |", "|---|---|---|---|---|---|"]
            for x in c["levels"]:
                L.append(f"| {x['label']} | {x['sources']} | {x['errors']} / {x['ref_words']} | {pct(x['accuracy'])} | "
                         f"{pct(x['floor'])} | {'yes' if x['ok'] else 'NO'} |")
            L.append("")
            L.append(f"Bound ranks a({c['lower_rank']}) and a({c['upper_rank']}) of {res['rule']['bootstrap']['resamples']}.")
        L.append("Not PASS because:" if c["reasons"] else "Every part holds.")
        L += [f"- {x}" for x in c["reasons"]]
        if c["notes"]:
            L.append("Noted (other criteria; not counted against accuracy):")
            L += [f"- {x}" for x in c["notes"]]
        if c["thread_counts"]:
            L += ["", "Every thread count in the files (only the judged one is judged): " + "; ".join(
                f"{t['threads']}{' (judged)' if t['judged'] else ''}: {t['rows']} rows, accuracy {pct(t['accuracy'])}, "
                f"core-s/audio-s max {t['cpu_core_s_per_audio_s_max']}, RTF max {t['rtf_max']}" for t in c["thread_counts"]) + "."]
    if res["rehearsal"]:
        L = [f"{STAMP} | {x}" if x else STAMP for x in L]
    return L


def inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def parse_threads(vals):
    out = {}
    for v in vals:
        cid, _, n = v.partition("=")
        if not cid or not n.isdigit() or int(n) < 1:
            raise Refuse(f"--threads {v!r}: expected ID=N")
        if cid in out:
            raise Refuse(f"--threads {cid} given twice")
        out[cid] = int(n)
    return out


def cmd_judge(a):
    if (a.source_field != "source" or a.level_field != "music_level") and not a.rehearsal:
        raise Refuse("--source-field/--level-field are for --rehearsal only: Phase 1 items carry source and music_level")
    out_dir = a.out_dir or os.path.join(SPIKE, "results", "judge-rehearsal" if a.rehearsal else "judge")
    if inside(out_dir, REPO) and not inside(out_dir, os.path.join(SPIKE, "results")):
        raise Refuse(f"--out-dir {out_dir}: inside the repository but not under {os.path.join(SPIKE, 'results')}")
    with open(a.rule, "rb") as f:
        rb = f.read()
    try:
        rule = json.loads(rb)
    except ValueError as e:
        raise Refuse(f"rule file {a.rule}: not JSON ({e})")
    rule_sha = hashlib.sha256(rb).hexdigest()
    cv = read_corpus(a.corpus, a.source_field, a.level_field)
    rows, inputs = [], []
    for path in a.jsonl:
        n = 0
        with open(path, "rb") as f:
            b = f.read()
        for i, line in enumerate(b.decode().splitlines(), 1):
            if line.strip():
                rows.append((f"{os.path.basename(path)}:{i}", json.loads(line)))
                n += 1
        inputs.append({"file": os.path.basename(path), "sha256": hashlib.sha256(b).hexdigest(), "rows": n})
    if len({i["file"] for i in inputs}) != len(inputs):
        raise Refuse("two results files share a name; the report names files by their base name")
    res = evaluate(rule, rule_sha, cv, rows, parse_threads(a.threads), a.rehearsal, inputs=inputs)
    os.makedirs(out_dir, exist_ok=True)
    tag = hashlib.sha256((rule_sha + "".join(i["sha256"] for i in inputs) +
                          canon(sorted(parse_threads(a.threads).items()))).encode()).hexdigest()[:12]
    stem = os.path.join(out_dir, f"{'REHEARSAL-' if a.rehearsal else ''}judge-{tag}")
    md = "\n".join(render(res)) + "\n"
    with open(stem + ".json", "w") as f:
        f.write(json.dumps(res, indent=1, sort_keys=True) + "\n")
    with open(stem + ".md", "w") as f:
        f.write(md)
    sys.stdout.write(md)
    print(f"{STAMP + ' | ' if a.rehearsal else ''}written: {stem}.json, {stem}.md", file=sys.stderr)


def cmd_template(a):
    if os.path.exists(a.out):
        raise Refuse(f"{a.out} exists: a rule file is written once and frozen; write a new one elsewhere")
    if (a.source_field != "source" or a.level_field != "music_level") and not a.rehearsal:
        raise Refuse("--source-field/--level-field are for --rehearsal only")
    import run  # noqa: E402  (already imported by rescore; for the presets' parameters)
    cv = read_corpus(a.corpus, a.source_field, a.level_field)
    speech = [v for v in cv["items"].values() if v["kind"] == "speech"]
    found = sorted({v["music_level"] for v in speech if isinstance(v["music_level"], str)})
    cfgs = []
    for spec in a.config:
        cid, _, rest = spec.partition("=")
        eng, _, th = rest.partition(":")
        if eng not in run.ENGINES:
            raise Refuse(f"--config {spec}: unknown engine {eng!r}")
        ns = types.SimpleNamespace(gate_opts=None, punct_mode=None, punct_opts=None)
        cfgs.append({"id": cid, "engine": eng, "threads": int(th) if th else "supplied",
                     "gate_params": json.loads(json.dumps(run.gate_config(eng, ns)[1])),
                     "punct_params": json.loads(json.dumps(run.punct_config(eng, ns)[1])),
                     "endpoint_rules_s": [2.4, 1.2, 20.0] if run.ENGINES[eng]["type"] == "sherpa" else None})
    if not cfgs:
        cfgs = [{"id": f"{FILL}: short name", "engine": f"{FILL}: run.py engine preset (--config writes this entry)",
                 "threads": "supplied", "gate_params": None, "punct_params": None, "endpoint_rules_s": None}]
    per_src = {}
    for v in speech:
        if isinstance(v["source"], str):
            per_src[v["source"]] = per_src.get(v["source"], 0) + (v["words"] or 0)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    rule = {
        "schema": SCHEMA, "purpose": "rehearsal" if a.rehearsal else "phase1",
        "frozen_by": a.frozen_by or f"{FILL}: the person who froze this rule",
        "frozen_utc": now if a.frozen_by else f"{FILL}: when it was frozen (UTC)",
        "decision": "D47 item (e), set by the owner 2026-12-14; docs/research/asr-accuracy-threshold.md",
        "mode": "clips", "threshold_accuracy": 0.95, "alpha": 0.05,
        "metric": "1 - WER as harness/metrics.py scores it, pooled: sum(sub + del + ins) / sum(ref_words) over speech items",
        "configurations": cfgs,
        "threads_rule": "threads 'supplied' = the lowest count meeting criterion 2 in the step 5 sweep, given as --threads ID=N",
        "judged_run": ("step 6 (README.md): the step 5 clips repeated under the step 6 patron load, run once per "
                       "configuration; a failed run is repeated in full and every attempt is judged and reported"),
        "bootstrap": {"unit": "source", "resamples": 10000, "seed": f"{FILL}: an integer"},
        "corpus": {"sha256": cv["sha256"], "min_sources": 40, "min_sources_per_level": 12,
                   "max_ref_words_per_source": f"{FILL}: the cap on reference words per source",
                   "music_levels": [{"label": x, "band": f"{FILL}: the band, in words"} for x in found] or
                                   [{"label": f"{FILL}: level {n}", "band": f"{FILL}: the band, in words"} for n in (1, 2, 3)],
                   "level_assignment": f"{FILL}: how a person assigns a level to each scene, before scoring"},
        "guards": {"level_floor_gap": 0.05, "held_lost_share_max": 0.01},
        "host": {"cpu_model_contains": "N100", "no_nvidia_gpu": True},
        "scoring_code_sha256": rescore.scoring_code_sha256(), "scoring_deps": rescore.scoring_deps(),
        "judge_sha256": sha256_file(os.path.abspath(__file__)),
    }
    if a.rehearsal:
        # nothing in a rehearsal rule is a decision: fill it from the corpus so it runs as is
        rule.update(frozen_by=a.frozen_by or "rehearsal (not frozen; not a Phase 1 rule)", frozen_utc=now)
        rule["bootstrap"]["seed"] = 20261214
        rule["corpus"].update(min_sources=len(per_src), max_ref_words_per_source=max(per_src.values()) if per_src else 1,
                              min_sources_per_level=min((len({v["source"] for v in speech if v["music_level"] == x})
                                                         for x in found), default=1),
                              music_levels=[{"label": x, "band": f"rehearsal: the corpus's {a.level_field} value"} for x in found],
                              level_assignment=f"rehearsal: the item's {a.level_field}; source = its {a.source_field}")
        rule["notes"] = (f"{STAMP}. Minimums, cap and levels are what this corpus has, so the corpus check passes; "
                         f"T, alpha, resamples, guards and host are D47's.")
    with open(a.out, "w") as f:
        f.write(json.dumps(rule, indent=1) + "\n")
    print(f"wrote {a.out}" + ("" if a.rehearsal else f": fill every {FILL!r}, then freeze it: "
                              f"harness/judge.py sha256 {a.out}, and record that sha256 in D47 item (e)"), file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("template", help="write a rule file to fill in and freeze (refuses to overwrite one)")
    t.add_argument("--corpus", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--config", action="append", default=[], help="ID=ENGINE[:THREADS], repeatable; THREADS omitted = supplied")
    t.add_argument("--frozen-by", default="")
    t.add_argument("--rehearsal", action="store_true", help="a rehearsal rule, filled from the corpus (never a Phase 1 rule)")
    t.add_argument("--source-field", default="source", help="rehearsal: the item field that names its source")
    t.add_argument("--level-field", default="music_level", help="rehearsal: the item field that names its level")
    h = sub.add_parser("sha256", help="print a rule file's sha256, to record in D47 item (e)")
    h.add_argument("rule")
    j = sub.add_parser("judge", help="judge re-scored rows against a frozen rule")
    j.add_argument("--rule", required=True)
    j.add_argument("--corpus", required=True)
    j.add_argument("--threads", action="append", default=[], help="ID=N for a configuration whose threads are 'supplied'")
    j.add_argument("--out-dir", default="", help="default results/judge/ (results/judge-rehearsal/ with --rehearsal)")
    j.add_argument("--rehearsal", action="store_true",
                   help=f"run the same computation on non-Phase-1 data; every line says {STAMP!r}; never 'met'")
    j.add_argument("--source-field", default="source", help="rehearsal: the item field that names its source")
    j.add_argument("--level-field", default="music_level", help="rehearsal: the item field that names its level")
    j.add_argument("jsonl", nargs="+", help="rescore.py output of the declared judged run")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "template":
            cmd_template(a)
        elif a.cmd == "sha256":
            print(f"{sha256_file(a.rule)}  {os.path.basename(a.rule)}")
        else:
            cmd_judge(a)
    except Refuse as e:
        pre = f"{STAMP} | " if getattr(a, "rehearsal", False) else ""
        what = "to judge" if a.cmd == "judge" else f"({a.cmd})"
        sys.stderr.write(f"{pre}judge.py: REFUSING {what}: {len(e.problems)} problem(s):\n" +
                         "".join(f"{pre}  - {x}\n" for x in e.problems[:40]) +
                         (f"{pre}  ... and {len(e.problems) - 40} more\n" if len(e.problems) > 40 else ""))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
