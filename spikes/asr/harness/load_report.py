"""Was a harness row under the patron load it is said to be under? (D47 Phase 1, step 6)

  python harness/rescore.py --corpus C.json --load-report step6-load.json --out R.jsonl results-*.jsonl

Pure: no clock is read, nothing is written. rescore.py calls it; summarize.py
shows what it recorded. cmd/patron-loadgen writes its report (schema
oab-patron-loadgen/1) only when it stops, after the harness rows, so the check
can only run after the run, which is what rescore.py is for.

Per row, against the report it is attached to (attach()):

  * the report windows overlapping the row's engine run (launch to exit,
    widened by the clock skew allowed between two hosts) give the minimum audio
    and caption clients connected and every flag those windows carry.
    LOAD_NOT_HELD: a minimum below what the generator was asked for, or a
    GENERATOR_* flag (the generator itself was short of CPU or scheduled late,
    so the load it claims is not what the appliance got), or a generator asked
    for less than step 6's load (REQUIRE: 100 audio, 100 captions; rescore.py
    --load-require-audio/--load-require-captions). The first hold window opens
    when the last patron is launched, before steady, so its minimum can hold
    the last joins: a row overlapping it can be flagged although it started
    after steady (the safe direction; step 6 starts the harness one window
    after steady).
  * LOAD_NOT_COVERED: the row does not lie inside the generator's steady load
    with step 6's margin: it starts before steady_utc, or the contiguous run of
    hold windows does not reach the row's end plus the margin (default: one
    report window, 60 s, the wait step 6 asks for after the harness); or the
    row cannot be placed on the report's clock at all.
  * LOAD_REPORT_MISMATCH: the report measured a different appliance from the
    one beside this row: its generator ran on the appliance it loaded and that
    host is not the row's; or it ran on the row's host and loaded another; or
    (generator on a third machine, the N100 run) the report's target address
    is not one of the addresses the row's host had (host.addr_sha8).
  * LOAD_TARGET_UNVERIFIED: the generator ran on another machine and nothing
    ties the appliance it loaded to the row's host: the row predates
    host.addr_sha8, or the target is a name the row's host was not known by.
    Not HELD: any report that overlaps the row in time would otherwise pass.
  * LOAD_REPORT_MISSING: run.py --load-report declared the row under load and
    no report was given for it.

Clock basis. The report's window bounds, steady_utc, started_utc and
ended_utc are Go time.Now() wall-clock readings formatted in UTC on the
GENERATOR's host. The harness stamps everything it measures on its own
monotonic clock, which has no relation to any wall clock and is never compared
with the report. What is compared is engine_utc: run.py reads the wall clock
(time.time) at engine launch and at exit, beside the monotonic clock; when the
two disagree on the row's duration by more than STEP_TOLERANCE_S the wall
clock was stepped during the row and the row cannot be placed (NOT_COVERED).
Rows written before engine_utc existed carry only `utc`, the wall clock in
whole seconds (truncated) taken after the engine exited and the appliance log
settled; their interval is inferred from it and the row's own durations and
widened to cover the truncation and the overheads (basis "inferred"). On one
host the two wall clocks are one clock. On two hosts (the N100 run: generator
on another machine) their offset is not measured here; the check assumes it is
within --load-clock-skew-s and widens the row by that much on both sides, and
the row records the assumption. Times without an explicit UTC offset are
refused rather than guessed.
"""
import datetime as dt
import hashlib
import json
import ipaddress
import os
import re
import urllib.parse

SCHEMA = "oab-patron-loadgen/1"
WALL_BASIS = "wall clock UTC (time.time), harness host"
STEP_TOLERANCE_S = 0.5
FLAGS = ("LOAD_NOT_HELD", "LOAD_NOT_COVERED", "LOAD_REPORT_MISMATCH", "LOAD_TARGET_UNVERIFIED", "LOAD_REPORT_MISSING")
REQUIRE = {"audio": 100, "captions": 100}  # step 6: the D11 cap, and a caption socket per patron
_TOL = dt.timedelta(milliseconds=1)
_TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$")


def parse_utc(s):
    """RFC 3339 with an explicit offset -> aware datetime (fraction cut to µs).
    A time without an offset has no clock basis: ValueError."""
    m = _TS.match(s or "")
    if not m:
        raise ValueError(f"not an RFC 3339 time with an explicit UTC offset: {s!r}")
    frac = (m.group(2) or "")[:6].ljust(6, "0")
    off = "+00:00" if m.group(3) == "Z" else m.group(3)
    return dt.datetime.fromisoformat(f"{m.group(1)}.{frac}{off}").astimezone(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_from_epoch(s):
    return dt.datetime.fromtimestamp(s, dt.timezone.utc)


def sha8(hostname):
    """run.py's host.hostname_sha8 of a host name."""
    return hashlib.sha256(hostname.encode()).hexdigest()[:8]


def norm_ip(s):
    """An IP address literal in one canonical text form (IPv6 zone dropped), or None."""
    try:
        return ipaddress.ip_address(str(s).split("%", 1)[0]).compressed
    except ValueError:
        return None


def addr_sha8(s):
    """run.py's host.addr_sha8 entry for an address literal."""
    return sha8(norm_ip(s))


def target_on_row_host(r, rep):
    """(True/False/None, why): is the appliance the report loaded on the row's
    host? None when nothing recorded can tell."""
    gen = rep.get("generator") or {}
    host = (urllib.parse.urlsplit((rep.get("target") or {}).get("base") or "").hostname or "").lower().rstrip(".")
    rh = r.get("host") or {}
    on_row_host = None if not (rh.get("hostname_sha8") and gen.get("hostname")) else sha8(gen["hostname"]) == rh["hostname_sha8"]
    ip = norm_ip(host)
    if host == "localhost" or (ip and ipaddress.ip_address(ip).is_loopback) or gen.get("same_host_as_target"):
        if on_row_host is None:
            return None, "the generator loaded its own host's appliance, and the generator's or the row's host is unknown"
        return on_row_host, ("the generator loaded its own host's appliance (same_host_as_target or a loopback target), "
                             + ("which is" if on_row_host else "which is not") + " the row's host")
    if not host:
        return None, "the report records no target address"
    if ip:
        if not rh.get("addr_sha8"):
            return None, (f"the target {host} cannot be compared with the row's host: the row records no host addresses "
                          f"(host.addr_sha8; it predates them)")
        if addr_sha8(ip) in rh["addr_sha8"]:
            return True, f"the target {host} is an address of the row's host"
        return False, f"the target {host} is not an address the row's host had when the harness started (host.addr_sha8)"
    names = set(rh.get("name_sha8") or []) | ({rh["hostname_sha8"]} if rh.get("hostname_sha8") else set())
    if sha8(host) in names:
        return True, f"the target {host} is a name of the row's host"
    return None, (f"the target {host} is a name the row's host was not recorded under; it may be an alias, so the "
                  f"appliance it reached cannot be tied to the row's host (give the generator the appliance's address)")


def load(path):
    """A report as a view: the report, its parsed windows and times, its file hash."""
    with open(path, "rb") as fh:
        b = fh.read()
    rep = json.loads(b)
    return view(rep, os.path.basename(path), hashlib.sha256(b).hexdigest()[:16])


def view(rep, name="report", sha16=None):
    if rep.get("schema") != SCHEMA:
        raise ValueError(f"{name}: schema {rep.get('schema')!r}, not {SCHEMA}")
    wins = []
    for w in rep.get("windows") or []:
        wins.append((parse_utc(w["start_utc"]), parse_utc(w["end_utc"]), w))
    wins.sort(key=lambda x: x[0])
    return {"name": name, "sha16": sha16, "rep": rep, "windows": wins,
            "started": parse_utc(rep["started_utc"]), "ended": parse_utc(rep["ended_utc"]),
            "steady": parse_utc(rep["steady_utc"]) if rep.get("steady_utc") else None}


def row_interval(r):
    """(start, end, basis, note) of the row's engine run, from engine launch to
    process exit, on the harness host's wall clock (UTC). start is None when the
    row cannot be placed on a wall clock; note says why."""
    eu = r.get("engine_utc")
    if eu:
        if eu.get("basis") != WALL_BASIS:
            return None, None, "unusable", f"engine_utc basis is {eu.get('basis')!r}, not {WALL_BASIS!r}"
        try:
            a, b = parse_utc(eu["launch"]), parse_utc(eu["exit"])
        except (KeyError, ValueError) as e:
            return None, None, "unusable", f"engine_utc: {e}"
        if eu.get("wall_s") is not None and eu.get("monotonic_s") is not None:
            moved = eu["wall_s"] - eu["monotonic_s"]
            if abs(moved) > STEP_TOLERANCE_S:
                return None, None, "unusable", (f"the wall clock moved {moved:+.3f} s against the monotonic clock during the "
                                                f"row (stepped), so its wall-clock interval is not its real one")
        return a, b, "measured", "engine_utc: wall clock read at engine launch and exit"
    try:
        utc = parse_utc(r.get("utc"))
    except ValueError as e:
        return None, None, "unusable", f"row utc: {e}"
    need = ("audio_s", "tail_s", "load_s", "eof_to_exit_s")
    if any(r.get(k) is None for k in need):
        return None, None, "unusable", "row has no engine_utc and lacks the durations to infer its interval from utc"
    settle = (r.get("appliance") or {}).get("settle_s") or 0.0
    # utc is truncated to the second and stamped after the appliance-log settle
    # (and the media-load stop); allow 1 s (5 s more with media load) of
    # overhead between engine exit and that stamp
    over = 1.0 + (5.0 if r.get("media_load") else 0.0)
    exit_hi = utc + dt.timedelta(seconds=1.0 - settle)
    exit_lo = utc - dt.timedelta(seconds=settle + over)
    feed = r["audio_s"] + r["tail_s"] + (r.get("pacing_late_ms_max") or 0) / 1000.0 + 0.05
    start = exit_lo - dt.timedelta(seconds=r["eof_to_exit_s"] + feed + r["load_s"] + 0.5)
    return start, exit_hi, "inferred", ("no engine_utc: inferred from the row's utc (whole seconds, after the appliance-log "
                                        "settle) minus its recorded load, feed and exit durations, widened for truncation and overhead")


def run_tag(r):
    """The harness invocation a row came from (run.py's run_tag, the run_id prefix)."""
    return str(r.get("run_id") or "").split("-", 1)[0] or None


def _overlap_s(a, b, c, d):
    return max(0.0, (min(b, d) - max(a, c)).total_seconds())


def attach(rows, views, skew_cross_s=1.0):
    """For each row, (view or None, how): which report it is checked against.

    how = "overlap": the row's run overlaps the report's span (the one it
    overlaps most); "invocation": another row of the same harness invocation
    does, so this one was meant to be under the same load (a generator stopped
    before the harness finished); "declared": run.py --load-report named it;
    "missing": declared, and no such report was given; None: not attached, the
    row is left as it is (idle, or not a step 6 row)."""
    out = []
    for r in rows:
        a, b, _basis, _n = row_interval(r)
        best, bo = None, 0.0
        if a is not None:
            for v in views:
                sk = dt.timedelta(seconds=0 if _same_clock(r, v) else skew_cross_s)
                o = _overlap_s(a - sk, b + sk, v["started"], v["ended"])
                if o > bo:
                    best, bo = v, o
        out.append([best, "overlap" if best else None])
    by_tag = {}
    for r, (v, how) in zip(rows, out):
        if how == "overlap" and run_tag(r):
            by_tag.setdefault(run_tag(r), {}).setdefault(id(v), [v, 0])[1] += 1
    for r, slot in zip(rows, out):
        if slot[1]:
            continue
        tag = by_tag.get(run_tag(r))
        if tag:
            slot[:] = [max(tag.values(), key=lambda x: x[1])[0], "invocation"]
            continue
        decl = r.get("load_report_declared")
        if decl:
            named = [v for v in views if v["name"] == os.path.basename(decl)]
            slot[:] = [named[0], "declared"] if named else [None, "missing"]
    return [tuple(s) for s in out]


def _same_clock(r, v):
    rh = (r.get("host") or {}).get("hostname_sha8")
    gh = (v["rep"].get("generator") or {}).get("hostname")
    return bool(rh and gh and sha8(gh) == rh)


def check(r, v, how="overlap", skew_cross_s=1.0, margin_s=None, require=None):
    """The row's load fields against report view v (see the module docstring).
    require: the least load the generator must have been asked for (REQUIRE)."""
    require = dict(REQUIRE if require is None else require)
    rep = v["rep"]
    cfg, gen = rep.get("config") or {}, rep.get("generator") or {}
    asked_a, asked_c = cfg.get("webrtc"), cfg.get("captions")
    margin = float(cfg.get("window_s") or 60.0) if margin_s is None else float(margin_s)
    rh, gh = (r.get("host") or {}).get("hostname_sha8"), gen.get("hostname")
    on_row_host = None if not (rh and gh) else sha8(gh) == rh
    out = {
        "report": v["name"], "report_sha256_16": v["sha16"], "attached_by": how, "label": rep.get("label"),
        "asked": {"audio": asked_a, "captions": asked_c, "feeds": cfg.get("feeds"), "srtp": cfg.get("srtp"),
                  "mdns": cfg.get("mdns"), "fetch_page": cfg.get("fetch_page")},
        "required": require, "target_host": urllib.parse.urlsplit((rep.get("target") or {}).get("base") or "").hostname,
        "same_host_as_target": gen.get("same_host_as_target"), "generator_on_row_host": on_row_host,
        "report_flags": rep.get("flags") or [], "steady_utc": rep.get("steady_utc"), "ended_utc": rep.get("ended_utc"),
        "end_reason": rep.get("end_reason"),
    }
    problems, reasons = [], []

    def bad(flag, why):
        if flag not in problems:
            problems.append(flag)
        reasons.append(why)

    if on_row_host:
        skew, clock = 0.0, "one clock: the report and the row are this host's wall clock (UTC)"
    else:
        skew = float(skew_cross_s)
        clock = (f"two clocks: the generator's and the harness host's wall clocks (UTC), offset not measured here, "
                 f"assumed within ±{skew:g} s" if on_row_host is False else
                 f"generator host unknown: treated as another clock, offset assumed within ±{skew:g} s")
    out.update(clock=clock, clock_skew_allowed_s=skew, margin_after_s=margin)
    if on_row_host is not None and gen.get("same_host_as_target") is not None:
        if gen["same_host_as_target"] and not on_row_host:
            bad("LOAD_REPORT_MISMATCH", "the generator ran on the appliance it loaded (same_host_as_target), and that "
                                        "host is not the one this row ran on")
        elif not gen["same_host_as_target"] and on_row_host:
            bad("LOAD_REPORT_MISMATCH", "the generator ran on this row's host but loaded an appliance on another host")
    tgt, tgt_why = target_on_row_host(r, rep)
    out.update(target_on_row_host=tgt, target_note=tgt_why)
    if tgt is False and "LOAD_REPORT_MISMATCH" not in problems:
        bad("LOAD_REPORT_MISMATCH", tgt_why)
    elif tgt is None and "LOAD_REPORT_MISMATCH" not in problems:
        bad("LOAD_TARGET_UNVERIFIED", tgt_why)
    for k, asked in (("audio", asked_a), ("captions", asked_c)):
        if not asked:
            bad("LOAD_NOT_HELD", f"the report does not say the generator was asked for any {k} clients")
        elif require.get(k) and asked < require[k]:
            bad("LOAD_NOT_HELD", f"the generator was asked for {asked} {k} clients, below the {require[k]} step 6 requires")
    if not r.get("appliance"):
        reasons.append("note: the row has no --appliance-log, so nothing in it ties the row to the appliance's host")

    a, b, basis, note = row_interval(r)
    out.update(row_interval_basis=basis, row_interval_note=note,
               row_interval_utc=[iso(a), iso(b)] if a is not None else None)
    if a is None:
        bad("LOAD_NOT_COVERED", "the row cannot be placed on the report's clock: " + note)
        return _finish(out, problems, reasons)
    sk = dt.timedelta(seconds=skew)
    lo, hi = a - sk, b + sk
    ov = [(ws, we, w) for ws, we, w in v["windows"] if ws < hi and we > lo]
    wflags = sorted({f for _s, _e, w in ov for f in (w.get("flags") or [])})
    out.update(windows_overlapping=len(ov), phases=sorted({w.get("phase") for _s, _e, w in ov}),
               audio_connected_min=min((w.get("audio_connected_min") for _s, _e, w in ov), default=None),
               captions_subscribed_min=min((w.get("captions_subscribed_min") for _s, _e, w in ov), default=None),
               window_flags=wflags)
    if ov:
        steady0 = v["steady"]
        for key, asked in (("audio_connected_min", asked_a), ("captions_subscribed_min", asked_c)):
            low = [ws for ws, _e, w in ov if asked and (w.get(key) is None or w[key] < asked)]
            if low:
                pre = (" (that window opened before steady_utc, so its minimum may be the last joins: start the harness "
                       "one window after steady)" if steady0 is not None and min(low) < steady0 else "")
                bad("LOAD_NOT_HELD", f"{key} {out[key]} < {asked} asked, in a window the row overlaps{pre}")
        for f in wflags:
            if f.startswith("GENERATOR_"):
                bad("LOAD_NOT_HELD", f"{f} in a window the row overlaps: the generator itself fell short")
    steady = v["steady"]
    need_end = hi + dt.timedelta(seconds=margin)
    if steady is None:
        bad("LOAD_NOT_COVERED", "the generator never reached steady (steady_utc null; NOT_ALL_JOINED)")
        cover_from = lo
    else:
        out["slack_before_s"] = round((lo - steady).total_seconds(), 3)
        if lo < steady:
            bad("LOAD_NOT_COVERED", f"the row starts {(steady - lo).total_seconds():.1f} s before the generator reached "
                                    f"steady ({rep.get('steady_utc')})")
        cover_from = max(lo, steady)
    # the contiguous run of hold windows from the row's start: a missing window
    # (a gap) or a report that ends early stops it
    cover = cover_from
    for ws, we, w in v["windows"]:
        if w.get("phase") == "hold" and ws <= cover + _TOL and we > cover:
            cover = we
    out["covered_to_utc"] = iso(cover) if cover > cover_from else None
    out["slack_after_s"] = round((cover - hi).total_seconds(), 3)
    if cover < need_end:
        if cover <= cover_from:
            why = "no hold window contains the row's start"
        elif cover < hi:
            why = f"the hold windows stop {(hi - cover).total_seconds():.1f} s before the row's end"
        else:
            why = (f"the hold windows reach only {(cover - hi).total_seconds():.1f} s past the row's end; step 6 asks for "
                   f"{margin:g} s (one report window) before the generator is stopped")
        bad("LOAD_NOT_COVERED", why)
    return _finish(out, problems, reasons)


def _finish(out, problems, reasons):
    out["problems"] = [f for f in FLAGS if f in problems]
    out["status"] = "HELD" if not problems else "NOT VERIFIED"
    out["reasons"] = reasons
    return out


def missing(r):
    return {"report": os.path.basename(r.get("load_report_declared") or ""), "attached_by": "missing",
            "status": "NOT VERIFIED", "problems": ["LOAD_REPORT_MISSING"],
            "reasons": [f"run.py --load-report declared {r.get('load_report_declared')!r}; no such report was given to rescore"]}


def apply(r, load_fields):
    """Replace the row's load block and LOAD_* flags with this check's."""
    r["load"] = load_fields
    r["flags"] = sorted((set(r.get("flags") or []) - set(FLAGS)) | set(load_fields["problems"]))
    return r


def unchecked(r):
    """A row run.py declared under a report that no rescore.py has checked yet."""
    return bool(r.get("load_report_declared")) and not r.get("load")


def mode_label(r):
    """The load part of summarize.py's group key, so loaded, partly loaded and
    idle rows never pool."""
    ld = r.get("load")
    if not ld and r.get("load_report_declared"):
        return "patron load NOT CHECKED (declared, not rescored with --load-report)"
    if not ld:
        return "no patron-load report"
    if ld.get("problems") == ["LOAD_REPORT_MISSING"]:
        return "patron load NOT VERIFIED (LOAD_REPORT_MISSING)"
    asked = ld.get("asked") or {}
    feeds = ",".join(f"{k}:{n}" for k, n in sorted((asked.get("feeds") or {}).items()))
    what = f"{asked.get('audio')} audio{f' ({feeds})' if feeds else ''} + {asked.get('captions')} captions"
    where = ", generator on the appliance's host" if ld.get("same_host_as_target") else ""
    if ld["status"] == "HELD":
        return f"patron load {what} held{where}"
    return f"patron load {what} NOT VERIFIED ({'/'.join(ld['problems'])}){where}"
