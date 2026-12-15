"""Phase 1 criterion 4, computed: the owner's accuracy rule (D47 item (e)) over
re-scored clips-mode rows. docs/research/asr-accuracy-threshold.md has the rule
and its reasons (decision line, Appendices D and E).

  python harness/judge.py template --corpus C.json --out RULE.json [--config ID=ENGINE[:THREADS]]...
  python harness/judge.py sha256 RULE.json
  python harness/judge.py judge --rule RULE.json --corpus C.json [--sweep S.jsonl]... [--out-dir DIR] R.jsonl...
  python harness/judge.py template --rehearsal --corpus C.json --out RULE.json --source-field F --level-field F ...
  python harness/judge.py judge --rehearsal --rule RULE.json --corpus C.json --source-field F --level-field F R.jsonl...

The rule file (schema oab-asr-phase1-rule/1) is written once, before step 5
(the thread sweep), with `template`, filled in by a person (every "FILL IN" is
refused), and frozen by recording its sha256 in D47 item (e) of DECISIONS.md
as "judged rule sha256 `<64 hex>`" (one such mark; a superseded rule's sha256
is written there in other words). Outside --rehearsal the judge refuses a rule
file whose sha256 is not that one. The rule holds Part 1 and Part 2 of the
decision line: threshold_accuracy (T), alpha, confidence_floor, the judged run
(declared in advance, Appendix E rule 8), the declared configurations (each
run.py engine preset with the gate, punctuation and endpoint parameters its
rows must carry, and its thread count: fixed, or "sweep" = the lowest count
meeting criterion 2 in the step 5 sweep, which the judge computes from the
--sweep files with the rule's criterion_2 caps), the bootstrap (unit source,
resamples, seed), the corpus (its file's sha256, the minimum sources, the cap
on reference words per source, the music levels with their bands, the minimum
sources per level, how a person assigns a level), the guards (level floor gap,
held-word cap), the patron load a row must have been checked against, the
required host, the sha256 of every scoring module (rescore.SCORING_CODE) and
the num2words version, judge.py's own sha256, and who froze it and when.
k = the number of declared configurations, derived, never written.

The thread count of a "sweep" configuration, from the --sweep files (step 5's
results, idle, one run.py invocation): its speech rows at each thread count,
one per corpus speech item; per count the audio-weighted mean (audio_s +
tail_s, as summarize.py) of cpu_core_s_per_audio_s and of rtf; the judged
count is the lowest whose two means are within criterion_2's caps (2.0 core-s
per audio-s, RTF 0.5). None within them: the configuration is NOT JUDGED (it
fails criterion 2; it still counts in k). Lag drift (criterion 2's long run)
is not part of the choice.

The computation, per declared configuration, over its rows at its thread
count (one row per corpus speech item, scored by rescore.py):

  * Accuracy = 1 - WER, pooled: 1 - sum(sub + del + ins) / sum(ref_words).
  * Bound: bootstrap over whole SOURCES (a source = one film or title; every
    scene of it is one source). Sources are sorted by id; random.Random(seed)
    draws, for each of B resamples, S source indices with randrange(S) (S =
    number of sources), and the resample's accuracy is 1 - (sum of the drawn
    sources' errors) / (sum of their reference words), as an exact fraction.
    The same seed is used for every configuration. Confidence c = max(1 -
    alpha/k, confidence_floor), exact (fractions): the owner chose a 99%
    one-sided bound (D47 (e)), and 1 - 0.05/k once k > 5 makes that
    stricter; a looser floor is refused. Quantile rule, nearest rank on the B sorted resample accuracies
    a(1) <= ... <= a(B): the one-sided lower bound is a(ceil((1 - c) * B))
    and the one-sided upper bound is a(ceil(c * B)), 1-based (B = 10,000,
    c = 99%: a(100) and a(9900)).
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
    --rehearsal, it is a rehearsal rule, its sha256 is not the one D47 item
    (e) records, or it loosens D47's recorded rule (D47_RULE: T >= 95%,
    alpha <= 0.05, a confidence floor >= 99%, >= 10,000 resamples, >= 40
    sources, three music levels, >= 12 sources per level, floor gap <= 5
    points, held cap <= 1%, criterion 2's caps, step 6's patron load, an N100
    host with no NVIDIA GPU);
  * this file, a scoring module on disk or num2words differ from the hashes
    and version the rule froze (the judge counts corpus words with
    metrics.norm_words, so it must be the frozen normalisation);
  * the corpus file's sha256 is not the rule's;
  * the corpus fails the rule: a speech item without a reference, source or
    music_level; a level that is not declared, or (outside --rehearsal) no
    corpus music_levels list, or one that differs from the rule's; fewer
    sources than the minimum; a level with fewer sources than its minimum; a
    source over the word cap;
  * a row of a declared configuration (any thread count) is not re-scored by
    this rule's code: no stamp, a different scoring_code_sha256 or
    scoring_deps, NOT_RESCORED, no rescored_utc, re-scored against another
    corpus (rescore_corpus_sha256), or against another version of its
    reference file (reference_sha256, not the corpus file's now: a corrected
    reference means re-scoring every candidate, Appendix E rule 10);
  * such a row ran from another corpus file (corpus_sha256), or its source,
    music_level or ref_words disagree with the corpus, or its item is not a
    speech item of the corpus; or it ran before the rule's frozen_utc;
  * such a row is continuous (loops != 1, or several items): the rule
    cannot be computed from one error total over many items;
  * such a row has an ill-typed field the judgement reads (threads, items,
    sub/del/ins/ref_words, or a gated row's gate_held_lost_words, which must
    be missing, null or a count from 0 to ref_words), or a run_id that does
    not name its run.py invocation (run_tag), engine and thread count;
  * an item appears more than once for one configuration and thread count:
    every attempt is reported, none is picked; judge each complete attempt
    in its own invocation;
  * a declared configuration's rows at its judged thread count come from
    more than one run.py invocation (attempts are never mixed), or do not
    cover every corpus speech item, or the files hold rows of it only at
    other thread counts (a configuration with none at all is "NOT RUN", not
    PASS, and still counts in k);
  * a "sweep" configuration without --sweep rows of it, or whose sweep rows
    are not one complete idle clips run from this corpus after the rule was
    frozen (several invocations, a missing or repeated item at a count, a
    declared patron load, a missing CPU or RTF figure).

A row of a configuration that is not declared (another engine, or the same
preset with other parameters) is never judged; it is counted and listed.
Non-speech and lyrics rows are criterion 5's, and are only counted.

Rows that CANNOT COUNT (a PASS becomes UNDECIDED), each decided on what it
says about the accuracy figure or the conditions D47 requires:

  * not the required host (host.cpu without the rule's substring, or an
    NVIDIA GPU loaded): dev-host and GTX 1080 figures never count; the same
    for the sweep rows a thread count was chosen from;
  * REFERENCE_NOT_HUMAN_VERIFIED, reference.human_verified not true, or a
    corpus reference that tools/refs.py verified() rejects;
  * no load block, or load.status not HELD (the LOAD_* flags are read through
    it), or HELD against less than the rule's load (load.required or
    load.asked below its audio and caption clients, set on rescore.py's
    command line, or load.margin_after_s below its margin): not shown to be
    under step 6's patron load;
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
import load_report  # noqa: E402  (REQUIRE: step 6's patron load)
import metrics  # noqa: E402
import refs as refs_tool  # noqa: E402
import rescore  # noqa: E402  (SCORING_CODE and the stamp; imports run)

SCHEMA = "oab-asr-phase1-rule/1"
STAMP = "REHEARSAL - NOT A PHASE 1 RESULT"
FILL = "FILL IN"
MARK = "judged rule sha256"  # how D47 item (e) records the rule in force: MARK `<64 hex>`
D47_ROW = "| (e) | Phase 1 accuracy pass threshold |"  # the D47 item (e) row of DECISIONS.md
VERDICTS = ("PASS", "FAIL", "UNDECIDED")

# D47 item (e) as the owner set it on 2026-12-14. Outside --rehearsal a rule may
# tighten any of these, never loosen one (changing them is the owner's, and a code change).
# confidence_floor: the owner's 99% (D47 (e)), a floor under 1 - alpha/k.
# criterion_2: D47 criterion 2's caps. load: step 6 (load_report.REQUIRE, one 60 s report window after the row).
D47_RULE = {"threshold_accuracy_min": 0.95, "alpha_max": 0.05, "confidence_floor_min": 0.99, "resamples_min": 10000,
            "min_sources_min": 40, "music_levels": 3, "min_sources_per_level_min": 12, "level_floor_gap_max": 0.05,
            "held_lost_share_max_max": 0.01, "host": "N100", "no_nvidia_gpu": True,
            "criterion_2": {"cpu_core_s_per_audio_s_max": 2.0, "rtf_max": 0.5},
            "load": {"audio": load_report.REQUIRE["audio"], "captions": load_report.REQUIRE["captions"],
                     "margin_after_s": 60.0}}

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
_TAG = re.compile(r"^(\d{8}T\d{6})-")  # run.py's run_tag, the start of every run_id of one invocation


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


def _fin(x):
    """A finite number (JSON may carry NaN or Infinity)."""
    return _num(x) and math.isfinite(x)


def parse_utc(s):
    """An ISO 8601 time with its UTC offset, as run.py and the template write it; None otherwise."""
    try:
        t = dt.datetime.fromisoformat(s) if isinstance(s, str) else None
    except ValueError:
        return None
    return t if t is not None and t.tzinfo is not None else None


def run_tag(r):
    """The run.py invocation a row came from: the run_tag its run_id starts with
    (run.py one(): <run_tag>-<engine>-t<threads>-...), or None when the run_id
    does not also name the row's engine and thread count."""
    rid = r.get("run_id")
    m = _TAG.match(rid) if isinstance(rid, str) else None
    if not m or not rid.startswith(f"{m.group(1)}-{r.get('engine')}-t{r.get('threads')}-"):
        return None
    return m.group(1)


def host_problems(r, rule):
    """Why the row did not run on the rule's host ([] when it did)."""
    h, rh = rule["host"], r.get("host") or {}
    out = []
    cpu = rh.get("cpu") or ""
    if not isinstance(cpu, str) or h["cpu_model_contains"] not in cpu:
        out.append(f"not the required host: CPU {cpu or 'unrecorded'!r} lacks {h['cpu_model_contains']!r} "
                   f"(dev-host figures never count)")
    if h["no_nvidia_gpu"] and rh.get("nvidia_gpus_loaded") != 0:
        out.append("an NVIDIA GPU was loaded on the host, or it is not recorded (GTX 1080 figures never count)")
    return out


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
    if isinstance(rule.get("frozen_utc"), str) and not has_fill(rule["frozen_utc"]) and parse_utc(rule["frozen_utc"]) is None:
        p.append("frozen_utc must be an ISO 8601 time with its UTC offset (e.g. 2026-12-20T09:00:00+00:00)")
    if not isinstance(rule.get("judged_run"), str) or not rule["judged_run"].strip():
        p.append("judged_run must say which run is judged, declared in advance (Appendix E rule 8)")
    if rule.get("mode") != "clips":
        p.append("mode must be 'clips' (continuous rows cannot be judged by this rule)")
    T, alpha = rule.get("threshold_accuracy"), rule.get("alpha")
    if not (_num(T) and 0 < T < 1):
        p.append("threshold_accuracy must be a fraction between 0 and 1 (0.95 = 95% word accuracy)")
    if not (_num(alpha) and 0 < alpha < 1):
        p.append("alpha must be between 0 and 1")
    if not (_num(rule.get("confidence_floor")) and 0 < rule["confidence_floor"] < 1):
        p.append("confidence_floor must be a fraction (0.99: no bound is taken below 99%, however small k)")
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
        if not ((_int(th) and th >= 1) or th == "sweep"):
            p.append(f"{where}.threads must be a thread count or 'sweep' (the lowest count meeting criterion 2 in "
                     f"the step 5 sweep, computed from --sweep)")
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
    c2 = rule.get("criterion_2") or {}
    for k in ("cpu_core_s_per_audio_s_max", "rtf_max"):
        if not (_num(c2.get(k)) and c2[k] > 0):
            p.append(f"criterion_2.{k} must be a positive number (D47 criterion 2's cap)")
    ld = rule.get("load") or {}
    for k in ("audio", "captions"):
        if not (_int(ld.get(k)) and ld[k] >= 1):
            p.append(f"load.{k} must be the least {k} clients a row's patron-load check required (step 6)")
    if not (_num(ld.get("margin_after_s")) and ld["margin_after_s"] >= 0):
        p.append("load.margin_after_s must be the least load, in seconds, shown past each row's end")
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
    if rule["host"]["no_nvidia_gpu"] is not d["no_nvidia_gpu"]:
        p.append("host.no_nvidia_gpu is not true: GTX 1080 figures never count (Appendix E rule 9)")
    if rule["confidence_floor"] < d["confidence_floor_min"]:
        p.append(f"confidence_floor {rule['confidence_floor']} is below D47's {d['confidence_floor_min']} (99% for up to 5)")
    for k, cap in d["criterion_2"].items():
        if rule["criterion_2"][k] > cap:
            p.append(f"criterion_2.{k} {rule['criterion_2'][k]} is above D47's {cap}")
    for k, least in d["load"].items():
        if rule["load"][k] < least:
            p.append(f"load.{k} {rule['load'][k]} is below step 6's {least}")
    return p


def config_key(c):
    """What makes rows one configuration: the preset and the parameters it ran with."""
    return (c.get("engine"), canon(c.get("gate_params")), canon(c.get("punct_params")), canon(c.get("endpoint_rules_s")))


def disk_state():
    """The hashes the judge checks against the rule, as they are on disk now."""
    return {"judge_sha256": sha256_file(os.path.abspath(__file__)), "scoring_code_sha256": rescore.scoring_code_sha256(),
            "scoring_deps": rescore.scoring_deps()}


def recorded_rule_sha(path):
    """The rule sha256 D47 item (e) records in DECISIONS.md (MARK `<hex>`), or None
    when it records none yet. Refuses a file without exactly one D47 (e) row, or
    a row that records more than one: exactly one rule is in force."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise Refuse(f"{path} cannot be read ({e}): the rule's sha256 is checked against D47 item (e) there")
    rows = [x for x in lines if x.startswith(D47_ROW)]
    if len(rows) != 1:
        raise Refuse(f"{path} has {len(rows)} D47 item (e) rows ({D47_ROW!r}); the judge needs exactly one")
    shas = sorted(set(re.findall(re.escape(MARK) + r" `([0-9a-f]{64})`", rows[0])))
    if len(shas) > 1:
        raise Refuse(f"D47 item (e) records {len(shas)} {MARK}s ({', '.join(x[:16] for x in shas)}): exactly one rule "
                     f"is in force; write a superseded one's sha256 there in other words")
    return shas[0] if shas else None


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
             "ref": it.get("ref"), "words": None, "verified": None, "ref_error": None, "ref_sha256": None}
        if v["kind"] == "speech" and it.get("ref"):
            try:
                ref, rsha = read_ref(it["ref"])
            except (OSError, ValueError) as e:
                v["ref_error"] = str(e)
                items[it["id"]] = v
                continue
            v["words"] = sum(len(metrics.norm_words(w)) for w, _s, _e in ref.get("words") or [])
            v["verified"] = refs_tool.verified(ref)
            v["ref_sha256"] = rsha
            ref_shas.append(f"{it['id']} {rsha}")
        items[it["id"]] = v
    digest = hashlib.sha256("\n".join(sorted(ref_shas)).encode()).hexdigest()
    return {"sha256": sha, "items": items, "music_levels": c.get("music_levels"), "references_sha256": digest,
            "fields": [source_field, level_field]}


def corpus_problems(cv, rule, rehearsal=False):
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
    if cv.get("music_levels") is None:
        if not rehearsal:
            p.append("the corpus has no top-level music_levels list: a Phase 1 corpus declares its levels "
                     "(README.md \"Corpus\")")
    elif not isinstance(cv["music_levels"], list) or sorted(map(str, cv["music_levels"])) != sorted(labels):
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

def clips_refusal(r):
    """Why the row is not one clips-mode item ('' when it is)."""
    its = r.get("items")
    if not isinstance(its, list) or not all(isinstance(x, str) for x in its):
        return "items is not a list of corpus item ids"
    if r.get("loops", 1) != 1 or len(its) != 1:
        return (f"a continuous row ({len(its)} items, loops {r.get('loops')}): only clips-mode rows (one item, "
                f"loops 1) can be judged")
    return ""


def frozen_refusal(r, rule, rehearsal, waived, what):
    """Why the row's run time does not follow the rule's freezing ('' when it does)."""
    t = parse_utc(r.get("utc"))
    if t is None:
        return "no utc (when the row ran)"
    if t < parse_utc(rule["frozen_utc"]):
        if rehearsal:
            waived.add(f"{what} run before the rule's frozen_utc are used (a rehearsal rule is written after its runs)")
            return ""
        return f"ran before the rule was frozen ({rule['frozen_utc']}): the rule is frozen before step 5"
    return ""


def row_refusals(r, cv, rule, rehearsal, waived, gated):
    """Why this row of a declared configuration cannot be judged at all (the caller names the row)."""
    p = []
    rc = rule["corpus"]
    why = clips_refusal(r)
    if why:
        return [why]
    item = r["items"][0]
    ci = cv["items"].get(item)
    if ci is None or ci["kind"] != "speech":
        p.append(f"item {item} is not a speech item of this corpus")
    if not _int(r.get("threads")) or r["threads"] < 1:
        p.append("threads is missing or not a thread count")
    elif run_tag(r) is None:
        p.append("its run_id does not name a run.py invocation, its engine and its thread count: attempts cannot be "
                 "told apart")
    for f in REFUSING_FLAGS:
        if f in (r.get("flags") or []):
            p.append(f"{f}: rescore.py could not re-score it (its transcript is missing)")
    if not r.get("rescored_utc") or not r.get("scoring_code_sha256"):
        p.append("not re-scored with a stamping rescore.py (no rescored_utc or scoring_code_sha256)")
    else:
        if canon(r["scoring_code_sha256"]) != canon(rule["scoring_code_sha256"]):
            sc = r["scoring_code_sha256"] if isinstance(r["scoring_code_sha256"], dict) else {}
            diff = sorted(k for k in set(rule["scoring_code_sha256"]) | set(sc)
                          if rule["scoring_code_sha256"].get(k) != sc.get(k))
            p.append(f"re-scored by other scoring code than the rule froze ({', '.join(diff)})")
        if canon(r.get("scoring_deps")) != canon(rule["scoring_deps"]):
            p.append(f"re-scored with num2words {(r.get('scoring_deps') or {}).get('num2words')}, "
                     f"not the rule's {rule['scoring_deps'].get('num2words')}")
        if r.get("rescore_corpus_sha256") != rc["sha256"]:
            p.append("re-scored against another corpus file (rescore_corpus_sha256)")
        if ci is not None and ci["kind"] == "speech":
            if r.get("reference_sha256") is None:
                p.append("no reference_sha256: re-scored by a rescore.py that does not record the reference it scored "
                         "against")
            elif canon(r["reference_sha256"]) != canon({item: ci["ref_sha256"]}):
                p.append("re-scored against another version of its reference file (reference_sha256): after a "
                         "correction, re-score every candidate (Appendix E rule 10)")
    for k, want in (("corpus_sha256", rc["sha256"]), ("source", ci and ci["source"]), ("music_level", ci and ci["music_level"])):
        if k not in r:
            if rehearsal:
                waived.add(f"rows without {k} (they predate it) are judged on the corpus's value")
            else:
                p.append(f"no {k}: run by a run.py older than the Phase 1 corpus fields")
        elif r[k] != want and ci is not None:
            p.append(f"{k} {r[k]!r} is not the corpus's {want!r}")
    why = frozen_refusal(r, rule, rehearsal, waived, "rows")
    if why:
        p.append(why)
    for k in ("sub", "del", "ins", "ref_words"):
        if not _int(r.get(k)) or r[k] < 0:
            p.append(f"{k} is missing or not a count")
    if ci is not None and _int(r.get("ref_words")) and ci["words"] is not None and r["ref_words"] != ci["words"]:
        p.append(f"ref_words {r['ref_words']} but the corpus reference has {ci['words']} words: "
                 f"scored against another reference")
    h = r.get("gate_held_lost_words")
    if gated and h is not None and not (_int(h) and 0 <= h and (not _int(r.get("ref_words")) or h <= r["ref_words"])):
        p.append(f"gate_held_lost_words {h!r} is not a count from 0 to the row's ref_words")
    return p


def cannot_count(r, rule, ci, gated):
    """(reason, ...) this row cannot count toward a PASS; [] when it can."""
    out = host_problems(r, rule)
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
    else:
        # HELD is judged against what rescore.py's command line required: hold it to the rule's load
        lm = rule["load"]
        for k in ("audio", "captions"):
            req, ask = (ld.get("required") or {}).get(k), (ld.get("asked") or {}).get(k)
            if not (_fin(req) and req >= lm[k] and _fin(ask) and ask >= lm[k]):
                out.append(f"patron load HELD against {ask} {k} clients asked and {req} required, below the rule's "
                           f"{lm[k]} (rescore.py --load-require-{k}): not step 6's load")
        m = ld.get("margin_after_s")
        if not (_fin(m) and m >= lm["margin_after_s"]):
            out.append(f"patron load HELD with {m} s shown past the row's end, below the rule's {lm['margin_after_s']:g} s "
                       f"(rescore.py --load-margin-s)")
    if gated and r.get("gate_held_lost_words") is None:
        out.append("gated row without gate_held_lost_words: its held words cannot be counted against the cap")
    return out


# ---------------------------------------------------------------- the thread count

def sweep_threads(cfgs, sweep, cv, rule, rehearsal, waived):
    """For each 'sweep' configuration, its step 5 sweep figures per thread count
    and the lowest count within criterion 2's caps (None: none is). Returns
    ({id: sweep summary}, problems that refuse the judgement, {ignored: n})."""
    caps = rule["criterion_2"]
    speech_ids = sorted(i for i, v in cv["items"].items() if v["kind"] == "speech")
    out, p, ignored = {}, [], {}
    want = {config_key(c): c for c in cfgs if c["threads"] == "sweep"}
    if want and not sweep:
        return {}, [f"configuration {c['id']}: its thread count is the lowest meeting criterion 2 in the step 5 sweep: "
                    f"give that sweep's results with --sweep" for c in want.values()], {}
    mine = {c["id"]: [] for c in want.values()}
    bad = {}
    for where, r in sweep:
        c = want.get(config_key(r)) if r.get("kind") == "speech" else None
        if c is None:
            key = "sweep rows not used (another kind, or not a 'sweep' configuration)"
            ignored[key] = ignored.get(key, 0) + 1
            continue
        why = [clips_refusal(r)]
        if not why[0]:
            ci = cv["items"].get(r["items"][0])
            if ci is None or ci["kind"] != "speech":
                why.append(f"item {r['items'][0]} is not a speech item of this corpus")
        if not _int(r.get("threads")) or r["threads"] < 1:
            why.append("threads is missing or not a thread count")
        elif run_tag(r) is None:
            why.append("its run_id does not name a run.py invocation, its engine and its thread count")
        for k in ("cpu_core_s_per_audio_s", "rtf", "audio_s", "tail_s"):
            if not (_fin(r.get(k)) and r[k] >= 0):
                why.append(f"{k} is missing or not a number: criterion 2 cannot be computed")
        if r.get("load_report_declared") or r.get("load"):
            why.append("it ran under a declared patron load: step 6, not the idle step 5 sweep")
        if "corpus_sha256" not in r:
            if rehearsal:
                waived.add("sweep rows without corpus_sha256 (they predate it) are used")
            else:
                why.append("no corpus_sha256: run by a run.py older than the Phase 1 corpus fields")
        elif r["corpus_sha256"] != rule["corpus"]["sha256"]:
            why.append("ran from another corpus file (corpus_sha256)")
        why.append(frozen_refusal(r, rule, rehearsal, waived, "sweep rows"))
        for x in why:
            if x:
                bad.setdefault("sweep: " + x, []).append(where)
        mine[c["id"]].append((where, r))
    for x, ws in bad.items():
        p.append(f"{x} ({len(ws)} row(s): {', '.join(ws[:3])}{' ...' if len(ws) > 3 else ''})")
    if p:
        return {}, p, ignored
    for c in want.values():
        cid, rs = c["id"], mine[c["id"]]
        if not rs:
            p.append(f"configuration {cid}: the --sweep files have no row of it, so its thread count cannot be computed")
            continue
        tags = sorted({run_tag(r) for _w, r in rs})
        if len(tags) > 1:
            if rehearsal:
                waived.add(f"configuration {cid}: sweep rows of {len(tags)} run.py invocations ({', '.join(tags)}) are used together")
            else:
                p.append(f"configuration {cid}: sweep rows from {len(tags)} run.py invocations ({', '.join(tags)}): "
                         f"the sweep is one run; give one complete attempt")
        by = {}
        for where, r in rs:
            by.setdefault(r["threads"], {}).setdefault(r["items"][0], []).append(where)
        counts = []
        for t in sorted(by):
            dup = sorted(i for i, ws in by[t].items() if len(ws) > 1)
            miss = sorted(set(speech_ids) - set(by[t]))
            if dup:
                p.append(f"configuration {cid}, sweep at {t} threads: item(s) {', '.join(dup[:5])} appear more than once")
            if miss:
                p.append(f"configuration {cid}, sweep at {t} threads: {len(miss)} corpus speech item(s) have no row "
                         f"({', '.join(miss[:5])}{' ...' if len(miss) > 5 else ''}): an incomplete sweep cannot choose")
            tr = [r for _w, r in rs if r["threads"] == t]
            sec = sum(r["audio_s"] + r["tail_s"] for r in tr)
            cpu = sum(r["cpu_core_s_per_audio_s"] * (r["audio_s"] + r["tail_s"]) for r in tr) / sec if sec else None
            rtf = sum(r["rtf"] * (r["audio_s"] + r["tail_s"]) for r in tr) / sec if sec else None
            ok = cpu is not None and rtf is not None and cpu <= caps["cpu_core_s_per_audio_s_max"] and rtf <= caps["rtf_max"]
            hp = sorted({x for r in tr for x in host_problems(r, rule)})
            counts.append({"threads": t, "rows": len(tr), "cpu_core_s_per_audio_s": dec(cpu, 4), "rtf": dec(rtf, 4),
                           "meets_criterion_2": ok, "host_problems": hp})
        chosen = next((x for x in counts if x["meets_criterion_2"]), None)
        out[cid] = {"run_tags": tags, "counts": counts, "chosen": chosen["threads"] if chosen else None,
                    "host_problems": chosen["host_problems"] if chosen else [],
                    "rule": f"the lowest count whose audio-weighted means are <= {caps['cpu_core_s_per_audio_s_max']:g} "
                            f"core-s per audio-s and RTF <= {caps['rtf_max']:g}"}
    return out, p, ignored


# ---------------------------------------------------------------- the judgement

def evaluate(rule, rule_sha, cv, rows, sweep=None, rehearsal=False, disk=None, inputs=None, recorded=None,
             sweep_inputs=None):
    """The judgement as one dict (written as JSON, rendered as markdown).
    rows, sweep: [(where, row)] in input order (sweep: step 5's rows, for the
    'sweep' configurations). recorded: the rule sha256 D47 item (e) records
    (recorded_rule_sha). Raises Refuse."""
    p = rule_problems(rule, rehearsal)
    if p:
        raise Refuse(["rule file: " + x for x in p])
    if not rehearsal:
        if recorded is None:
            p.append(f"D47 item (e) records no rule yet: freeze it by writing \"{MARK} `{rule_sha}`\" there "
                     f"(DECISIONS.md), before step 5")
        elif recorded != rule_sha:
            p.append(f"the rule file is {rule_sha[:16]}, not the {recorded[:16]} D47 item (e) records: a rule changed "
                     f"after freezing is not the rule")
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
    p = corpus_problems(cv, rule, rehearsal)
    if p:
        raise Refuse(["corpus fails the rule: " + x for x in p])

    cfgs = rule["configurations"]
    k = len(cfgs)
    waived = set()
    sw, p, ignored = sweep_threads(cfgs, sweep or [], cv, rule, rehearsal, waived)
    if p:
        raise Refuse(p)
    judged_threads = {c["id"]: (sw[c["id"]]["chosen"] if c["threads"] == "sweep" else c["threads"]) for c in cfgs}

    by_key = {config_key(c): c for c in cfgs}
    mine = {c["id"]: [] for c in cfgs}
    bad = {}
    for where, r in rows:
        if r.get("kind") != "speech":
            key = f"{r.get('kind')} rows (criterion 5, not judged here)"
            ignored[key] = ignored.get(key, 0) + 1
            continue
        c = by_key.get(config_key(r))
        if c is None:
            gp = r.get("gate_params")
            what = f"{r.get('engine')}" + (f" gate {canon(gp)}" if gp else "")
            for cc in cfgs:
                if cc["engine"] == r.get("engine"):
                    diff = [f for f in ("gate_params", "punct_params", "endpoint_rules_s") if canon(cc[f]) != canon(r.get(f))]
                    what += f" (declared {cc['id']} with other {', '.join(diff)}: {', '.join(canon(r.get(f)) for f in diff)})"
            key = f"speech rows of an undeclared configuration: {what}"
            ignored[key] = ignored.get(key, 0) + 1
            continue
        for x in row_refusals(r, cv, rule, rehearsal, waived, c["gate_params"] is not None):
            bad.setdefault(x, []).append(where)
        mine[c["id"]].append((where, r))
    for x, ws in bad.items():
        p.append(f"{x} ({len(ws)} row(s): {', '.join(ws[:3])}{' ...' if len(ws) > 3 else ''})")
    if p:
        raise Refuse(p)
    speech_ids = sorted(i for i, v in cv["items"].items() if v["kind"] == "speech")
    tags = {}
    for cid in sorted(mine):
        seen = {}
        for where, r in mine[cid]:
            seen.setdefault((r["threads"], r["items"][0]), []).append(where)
        for (th, item), ws in sorted(seen.items()):
            if len(ws) > 1:
                p.append(f"configuration {cid}, {th} threads: item {item} appears {len(ws)} times ({', '.join(ws)}): "
                         f"report every attempt, judge each complete attempt on its own")
        jt = judged_threads[cid]
        at = [r for _w, r in mine[cid] if r["threads"] == jt]
        if jt is not None and mine[cid] and not at:
            p.append(f"configuration {cid}: the judged files hold its rows at {sorted({r['threads'] for _w, r in mine[cid]})} "
                     f"threads but none at its judged {jt}: give the run at {jt} threads")
        tags[cid] = sorted({run_tag(r) for r in at})
        if len(tags[cid]) > 1:
            if rehearsal:
                waived.add(f"configuration {cid}: rows of {len(tags[cid])} run.py invocations ({', '.join(tags[cid])}) "
                           f"are judged together")
            else:
                p.append(f"configuration {cid}, {jt} threads: rows from {len(tags[cid])} run.py invocations "
                         f"({', '.join(tags[cid])}): attempts are never mixed; judge each complete attempt on its own")
        got = {r["items"][0] for r in at}
        if got and set(speech_ids) - got:
            miss = sorted(set(speech_ids) - got)
            p.append(f"configuration {cid}, {jt} threads: {len(miss)} corpus speech item(s) have no row "
                     f"({', '.join(miss[:5])}{' ...' if len(miss) > 5 else ''}): an incomplete run cannot be judged")
    if p:
        raise Refuse(p)

    T = Fraction(str(rule["threshold_accuracy"]))
    conf = max(1 - Fraction(str(rule["alpha"])) / k, Fraction(str(rule["confidence_floor"])))
    out_cfgs = [judge_config(c, judged_threads[c["id"]], mine[c["id"]], cv, rule, T, conf, sw.get(c["id"]), tags[c["id"]])
                for c in cfgs]
    met = (not rehearsal) and any(c["verdict"] == "PASS" for c in out_cfgs)
    res = {
        "schema": "oab-asr-phase1-judgement/1",
        "rehearsal": rehearsal, "stamp": STAMP if rehearsal else None,
        "rule": {"sha256": rule_sha, "recorded_in_d47": recorded, "purpose": rule["purpose"], "frozen_by": rule["frozen_by"],
                 "frozen_utc": rule["frozen_utc"], "judged_run": rule["judged_run"],
                 "threshold_accuracy": rule["threshold_accuracy"], "alpha": rule["alpha"], "k": k,
                 "confidence_floor": rule["confidence_floor"],
                 "confidence": f"{conf.numerator}/{conf.denominator}", "confidence_decimal": dec(conf),
                 "confidence_rule": "max(1 - alpha/k, confidence_floor)",
                 "bootstrap": rule["bootstrap"], "guards": rule["guards"], "host": rule["host"],
                 "criterion_2": rule["criterion_2"], "load": rule["load"],
                 "quantile": "nearest rank on the sorted resample accuracies: lower a(ceil((1-c)B)), upper a(ceil(cB)), 1-based"},
        "checked": {"corpus_sha256": cv["sha256"], "scoring_code_sha256": rule["scoring_code_sha256"],
                    "scoring_deps": rule["scoring_deps"], "judge_sha256": rule["judge_sha256"],
                    "references_sha256": cv["references_sha256"],
                    "note": "every judged row's stamp and reference, the scoring code and judge on disk, and the corpus "
                            "file equal the rule's" + ("" if rehearsal else "; the rule file is the one D47 item (e) records")},
        "corpus": corpus_summary(cv, rule),
        "inputs": inputs or [],
        "sweep_inputs": sweep_inputs or [],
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


def judge_config(c, threads, rows, cv, rule, T, conf, sweep=None, tags=()):
    gated = c["gate_params"] is not None
    out = {"id": c["id"], "engine": c["engine"], "gate_params": c["gate_params"], "gated": gated,
           "threads": threads, "run_tags": list(tags), "sweep": sweep,
           "threads_from": "rule" if c["threads"] != "sweep" else "the step 5 sweep (--sweep): " + sweep["rule"]}
    # every thread count in the files, for the record (only the judged one is judged)
    counts = {}
    for _w, r in rows:
        x = counts.setdefault(r["threads"], {"rows": 0, "errors": 0, "ref_words": 0, "cpu": [], "rtf": []})
        x["rows"] += 1
        x["errors"] += r["sub"] + r["del"] + r["ins"]
        x["ref_words"] += r["ref_words"]
        if _fin(r.get("cpu_core_s_per_audio_s")):
            x["cpu"].append(r["cpu_core_s_per_audio_s"])
        if _fin(r.get("rtf")):
            x["rtf"].append(r["rtf"])
    out["thread_counts"] = [{"threads": t, "judged": t == threads, "rows": x["rows"], "errors": x["errors"],
                             "ref_words": x["ref_words"],
                             "accuracy": dec(1 - Fraction(x["errors"], x["ref_words"])) if x["ref_words"] else None,
                             "cpu_core_s_per_audio_s_max": max(x["cpu"]) if x["cpu"] else None,
                             "rtf_max": max(x["rtf"]) if x["rtf"] else None}
                            for t, x in sorted(counts.items())]
    if threads is None:
        caps = rule["criterion_2"]
        out.update(verdict="NOT JUDGED", bound_verdict=None, notes=[],
                   reasons=[f"criterion 2: no thread count in the step 5 sweep is within {caps['cpu_core_s_per_audio_s_max']:g} "
                            f"core-s per audio-s and RTF {caps['rtf_max']:g}, so it has no judged thread count"])
        return out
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
    inv += [f"its thread count was chosen from sweep rows that cannot count: {x}" for x in (sweep or {}).get("host_problems", [])]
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
          f"Rule sha256 `{rl['sha256']}` ({rl['purpose']}, frozen by {rl['frozen_by']}, {rl['frozen_utc']}"
          f"{'; the one D47 item (e) records' if rl['recorded_in_d47'] == rl['sha256'] else '; not checked against D47'}). "
          f"Judged run: {rl['judged_run']}. "
          f"T = {pct(rl['threshold_accuracy'])} word accuracy (1 - WER, pooled). k = {rl['k']} declared, so each is "
          f"judged at a one-sided {rl['confidence_decimal'] * 100:g}% bound ({rl['confidence']} = "
          f"{rl['confidence_rule']}, floor {rl['confidence_floor'] * 100:g}%): bootstrap over whole "
          f"sources, {rl['bootstrap']['resamples']} resamples, seed {rl['bootstrap']['seed']}; quantile: {rl['quantile']}. "
          f"Guards: each level >= T - {rl['guards']['level_floor_gap'] * 100:g} points; held reference words <= "
          f"{rl['guards']['held_lost_share_max'] * 100:g}% if gated. Host: CPU contains {rl['host']['cpu_model_contains']!r}"
          f"{', no NVIDIA GPU' if rl['host']['no_nvidia_gpu'] else ''}. Patron load: HELD against at least "
          f"{rl['load']['audio']} audio and {rl['load']['captions']} caption clients, {rl['load']['margin_after_s']:g} s "
          f"past each row. Criterion 2 (a 'sweep' thread count): <= {rl['criterion_2']['cpu_core_s_per_audio_s_max']:g} "
          f"core-s per audio-s and RTF <= {rl['criterion_2']['rtf_max']:g}.", "",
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
    if res["sweep_inputs"]:
        L.append("Sweep (step 5): " + "; ".join(f"{i['file']} `{i['sha256'][:16]}` ({i['rows']} rows)"
                                               for i in res["sweep_inputs"]) + ".")
    if res["ignored_rows"]:
        L.append("Not judged: " + "; ".join(f"{n} {k}" for k, n in res["ignored_rows"].items()) + ".")
    for w in res["rehearsal_waivers"]:
        L.append(f"Rehearsal waiver: {w}.")
    L += ["", "| configuration | engine | threads | rows | sources | errors / words | WER | accuracy | lower | upper | bound | "
              "held lost (cap) | verdict |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in res["configurations"]:
        if c["verdict"] in ("NOT RUN", "NOT JUDGED"):
            L.append(f"| {c['id']} | {c['engine']} | {c['threads'] or '-'} | {c.get('rows', 0)} | - | - | - | - | - | - | - | - | "
                     f"{c['verdict']} |")
            continue
        h = c["held"]
        hs = f"{pct(h['share'])} ({pct(h['cap'])})" if h["gate"] else "no gate"
        L.append(f"| {c['id']} | {c['engine']} | {c['threads']} | {c['rows']} | {c['sources']} | {c['errors']} / {c['ref_words']} | "
                 f"{pct(c['wer'])} | {pct(c['accuracy'])} | {pct(c['lower'])} | {pct(c['upper'])} | {c['bound_verdict']} | "
                 f"{hs} | **{c['verdict']}** |")
    for c in res["configurations"]:
        L += ["", f"### {c['id']}: {c['verdict']}", ""]
        L.append(f"Engine {c['engine']}, {c['threads'] or 'no'} threads ({c['threads_from']})"
                 + (f", gate {canon(c['gate_params'])}" if c["gated"] else ", no gate")
                 + (f"; judged rows from run {', '.join(c['run_tags'])}" if c["run_tags"] else "") + ".")
        if c["sweep"]:
            L.append(f"Step 5 sweep (run {', '.join(c['sweep']['run_tags'])}), audio-weighted: " + "; ".join(
                f"{t['threads']} threads: {t['rows']} rows, core-s/audio-s {t['cpu_core_s_per_audio_s']}, RTF {t['rtf']}"
                f"{' (meets criterion 2)' if t['meets_criterion_2'] else ''}" for t in c["sweep"]["counts"]) + ".")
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


def read_rows(paths):
    """([(where, row)], [{file, sha256, rows}]) from results files, in order."""
    rows, inputs = [], []
    for path in paths:
        n = 0
        with open(path, "rb") as f:
            b = f.read()
        for i, line in enumerate(b.decode().splitlines(), 1):
            if line.strip():
                try:
                    r = json.loads(line)
                except ValueError as e:
                    raise Refuse(f"{path}:{i}: not JSON ({e})")
                if not isinstance(r, dict):
                    raise Refuse(f"{path}:{i}: not a result row")
                rows.append((f"{os.path.basename(path)}:{i}", r))
                n += 1
        inputs.append({"file": os.path.basename(path), "sha256": hashlib.sha256(b).hexdigest(), "rows": n})
    return rows, inputs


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
    rows, inputs = read_rows(a.jsonl)
    sweep, sweep_inputs = read_rows(a.sweep)
    if len({i["file"] for i in inputs}) != len(inputs) or len({i["file"] for i in sweep_inputs}) != len(sweep_inputs):
        raise Refuse("two results files share a name; the report names files by their base name")
    recorded = None if a.rehearsal else recorded_rule_sha(a.decisions)
    res = evaluate(rule, rule_sha, cv, rows, sweep, a.rehearsal, inputs=inputs, recorded=recorded, sweep_inputs=sweep_inputs)
    os.makedirs(out_dir, exist_ok=True)
    # named by everything the judgement read: the rule, the corpus references, the judged and the sweep rows
    tag = hashlib.sha256(canon([rule_sha, cv["sha256"], cv["references_sha256"], [i["sha256"] for i in inputs],
                                [i["sha256"] for i in sweep_inputs]]).encode()).hexdigest()[:12]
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
        if th and not (th.isdigit() and int(th) >= 1):
            raise Refuse(f"--config {spec}: THREADS must be a thread count")
        cfgs.append({"id": cid, "engine": eng, "threads": int(th) if th else "sweep",
                     "gate_params": json.loads(json.dumps(run.gate_config(eng, ns)[1])),
                     "punct_params": json.loads(json.dumps(run.punct_config(eng, ns)[1])),
                     # run.py's --rule1/2/3 defaults, as every row of a run without them records
                     "endpoint_rules_s": list(run.ENDPOINT_RULES_S) if run.ENGINES[eng]["type"] == "sherpa" else None})
    if not cfgs:
        cfgs = [{"id": f"{FILL}: short name", "engine": f"{FILL}: run.py engine preset (--config writes this entry)",
                 "threads": "sweep", "gate_params": None, "punct_params": None, "endpoint_rules_s": None}]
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
        "mode": "clips", "threshold_accuracy": 0.95, "alpha": 0.05, "confidence_floor": 0.99,
        "metric": "1 - WER as harness/metrics.py scores it, pooled: sum(sub + del + ins) / sum(ref_words) over speech items",
        "configurations": cfgs,
        "threads_rule": ("threads 'sweep' = the lowest count meeting criterion 2 in the step 5 sweep, computed by the "
                         "judge from the sweep's rows (--sweep) with criterion_2's caps"),
        "criterion_2": dict(D47_RULE["criterion_2"]),
        "judged_run": ("step 6 (README.md): the step 5 clips repeated under the step 6 patron load, run once per "
                       "configuration; a failed run is repeated in full and every attempt is judged and reported"),
        "bootstrap": {"unit": "source", "resamples": 10000, "seed": f"{FILL}: an integer"},
        "corpus": {"sha256": cv["sha256"], "min_sources": 40, "min_sources_per_level": 12,
                   "max_ref_words_per_source": f"{FILL}: the cap on reference words per source",
                   "music_levels": [{"label": x, "band": f"{FILL}: the band, in words"} for x in found] or
                                   [{"label": f"{FILL}: level {n}", "band": f"{FILL}: the band, in words"} for n in (1, 2, 3)],
                   "level_assignment": f"{FILL}: how a person assigns a level to each scene, before scoring"},
        "guards": {"level_floor_gap": 0.05, "held_lost_share_max": 0.01},
        "load": dict(D47_RULE["load"]),
        "host": {"cpu_model_contains": "N100", "no_nvidia_gpu": True},
        "scoring_code_sha256": rescore.scoring_code_sha256(), "scoring_deps": rescore.scoring_deps(),
        "judge_sha256": sha256_file(os.path.abspath(__file__)),
    }
    if a.rehearsal:
        # nothing in a rehearsal rule is a decision: fill it from the corpus so it runs as is
        rule.update(frozen_by=a.frozen_by or "rehearsal (not frozen; not a Phase 1 rule)", frozen_utc=now,
                    judged_run="rehearsal: the rows given on the command line; not a declared Phase 1 run",
                    decision="none: a rehearsal of harness/judge.py, not D47 item (e)'s rule")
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
                              f"harness/judge.py sha256 {a.out}, and record it in D47 item (e) as \"{MARK} `<sha256>`\""),
          file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("template", help="write a rule file to fill in and freeze (refuses to overwrite one)")
    t.add_argument("--corpus", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--config", action="append", default=[],
                   help="ID=ENGINE[:THREADS], repeatable; THREADS omitted = sweep (the judge computes it from step 5)")
    t.add_argument("--frozen-by", default="")
    t.add_argument("--rehearsal", action="store_true", help="a rehearsal rule, filled from the corpus (never a Phase 1 rule)")
    t.add_argument("--source-field", default="source", help="rehearsal: the item field that names its source")
    t.add_argument("--level-field", default="music_level", help="rehearsal: the item field that names its level")
    h = sub.add_parser("sha256", help="print a rule file's sha256, to record in D47 item (e)")
    h.add_argument("rule")
    j = sub.add_parser("judge", help="judge re-scored rows against a frozen rule")
    j.add_argument("--rule", required=True)
    j.add_argument("--corpus", required=True)
    j.add_argument("--sweep", action="append", default=[],
                   help="step 5's results (the idle thread sweep), repeatable: a 'sweep' configuration is judged at the "
                        "lowest thread count meeting criterion 2 in them")
    j.add_argument("--decisions", default=os.path.join(REPO, "DECISIONS.md"),
                   help="the file whose D47 item (e) records the rule's sha256 (default: the repository's DECISIONS.md)")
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
            print(f"{sha256_file(a.rule)}  {os.path.basename(a.rule)}  (record in D47 item (e) as: {MARK} "
                  f"`{sha256_file(a.rule)}`)")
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
