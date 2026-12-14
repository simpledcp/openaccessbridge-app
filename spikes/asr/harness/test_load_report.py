"""Spike-local checks of the step 6 load check (harness/load_report.py).

  $PY -I harness/test_load_report.py

Run by hand; NOT part of make check (this directory is outside the Go module).
Pure: synthetic patron-loadgen reports (schema oab-patron-loadgen/1, shaped
like cmd/patron-loadgen's) and synthetic harness rows; no file, no clock.
"""
import copy
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import load_report as lr  # noqa: E402
import summarize  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not cond:
        FAILS.append(name)


T0 = dt.datetime(2026, 12, 14, 16, 0, 0, tzinfo=dt.timezone.utc)
HOST = "n100-box"
TARGET_IP = "192.0.2.1"  # the appliance in report(): the row's host's address in row()


def t(s):
    return T0 + dt.timedelta(seconds=s)


def go(s):
    """A time as patron-loadgen writes it (RFC 3339, nanoseconds, Z)."""
    return t(s).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"


def window(a, b, phase="hold", audio=100, caps=100, flags=()):
    return {"start_utc": go(a), "end_utc": go(b), "phase": phase, "audio_connected_min": audio,
            "audio_connected_end": audio, "captions_subscribed_min": caps, "captions_subscribed_end": caps,
            "flags": list(flags)}


def report(gen_host=HOST, same_host=True, steady=20.0, windows=None, flags=("SAME_HOST",)):
    """ramp 0-20 s, steady at 20 s, hold windows of 60 s to 200 s and a last short one to 210 s."""
    if windows is None:
        windows = [window(0, 20, "ramp", 0, 0), window(20, 80), window(80, 140), window(140, 200), window(200, 210)]
    return {"schema": lr.SCHEMA, "label": "test", "started_utc": go(0), "steady_utc": go(steady) if steady is not None else None,
            "hold_start_utc": go(19.8), "ended_utc": go(211), "end_reason": "signal",
            "target": {"base": "http://192.0.2.1:8080"},
            "config": {"webrtc": 100, "captions": 100, "feeds": {"HI": 50, "VI-N": 50}, "srtp": "libwebrtc", "mdns": "gather",
                       "fetch_page": True, "window_s": 60},
            "generator": {"hostname": gen_host, "same_host_as_target": same_host}, "windows": windows, "flags": list(flags)}


def row(launch=30.0, exit_=90.0, host=HOST, run_id="20261214T080000-eng-t2-item-abc123", **kw):
    r = {"run_id": run_id, "engine": "eng", "threads": 2, "items": ["item"], "kind": "speech", "flags": ["HOST_CONTENDED"],
         "host": {"hostname_sha8": lr.sha8(host), "addr_sha8": [lr.addr_sha8(TARGET_IP), lr.addr_sha8("fe80::1")],
                  "name_sha8": [lr.sha8(host), lr.sha8(host + ".local")]}, "appliance": {"log": "media.log", "settle_s": 3.0},
         "engine_utc": {"launch": t(launch).isoformat(timespec="microseconds"), "exit": t(exit_).isoformat(timespec="microseconds"),
                        "basis": lr.WALL_BASIS, "wall_s": exit_ - launch, "monotonic_s": exit_ - launch}}
    r.update(kw)
    return r


def run(r, rep=None, **kw):
    return lr.check(r, lr.view(rep or report()), **kw)


def coverage_tests():
    ld = run(row())
    check("baseline: inside steady load with the 60 s margin -> HELD",
          ld["status"] == "HELD" and ld["problems"] == [] and ld["audio_connected_min"] == 100
          and ld["captions_subscribed_min"] == 100 and ld["windows_overlapping"] == 2 and ld["clock_skew_allowed_s"] == 0,
          f"{ld['status']} {ld['reasons']}")
    check("baseline records the report's essentials",
          ld["asked"]["audio"] == 100 and ld["asked"]["feeds"] == {"HI": 50, "VI-N": 50} and ld["same_host_as_target"] is True
          and ld["generator_on_row_host"] is True and ld["row_interval_basis"] == "measured")
    ld = run(row(launch=10.0))
    check("row starts before steady -> LOAD_NOT_COVERED (and NOT_HELD: the ramp window it overlaps had 0)",
          "LOAD_NOT_COVERED" in ld["problems"] and "LOAD_NOT_HELD" in ld["problems"] and "ramp" in ld["phases"], str(ld["reasons"]))
    ld = run(row(launch=150.0, exit_=215.0))
    check("row ends after the last window -> LOAD_NOT_COVERED, not NOT_HELD",
          ld["problems"] == ["LOAD_NOT_COVERED"] and "before the row's end" in " ".join(ld["reasons"]), str(ld["reasons"]))
    ld = run(row(launch=100.0, exit_=160.0))
    check("row ends 50 s before the generator stopped: under step 6's 60 s margin -> LOAD_NOT_COVERED",
          ld["problems"] == ["LOAD_NOT_COVERED"] and ld["slack_after_s"] == 50.0, f"{ld['problems']} {ld.get('slack_after_s')}")
    check("the same row with --load-margin-s 30 -> HELD", run(row(launch=100.0, exit_=160.0), margin_s=30)["status"] == "HELD")
    rep = report()
    del rep["windows"][2]  # a gap 80-140 s
    ld = run(row(launch=30.0, exit_=70.0), rep)
    check("a missing window inside the margin (gap in the series) -> LOAD_NOT_COVERED",
          ld["problems"] == ["LOAD_NOT_COVERED"], str(ld["reasons"]))
    ld = run(row(), report(steady=None))
    check("steady never reached (NOT_ALL_JOINED) -> LOAD_NOT_COVERED", "LOAD_NOT_COVERED" in ld["problems"], str(ld["reasons"]))
    ld = run(row(launch=20.5, exit_=60.0))
    check("row starting 0.5 s after steady on ONE host -> HELD", ld["status"] == "HELD", str(ld["reasons"]))


def held_tests():
    rep = report()
    rep["windows"][2]["audio_connected_min"] = 99  # 80-140 s
    ld = run(row(launch=30.0, exit_=90.0), rep)
    check("a window with audio min 99 that the row overlaps -> LOAD_NOT_HELD",
          ld["problems"] == ["LOAD_NOT_HELD"] and ld["audio_connected_min"] == 99, str(ld["reasons"]))
    ld = run(row(launch=30.0, exit_=70.0), rep)
    check("the 99 window lies only in the margin, not under the row -> HELD", ld["status"] == "HELD", str(ld["reasons"]))
    rep = report()
    rep["windows"][1]["captions_subscribed_min"] = 99
    check("captions min 99 -> LOAD_NOT_HELD", run(row(), rep)["problems"] == ["LOAD_NOT_HELD"])
    rep = report()
    rep["windows"][2]["flags"] = ["GENERATOR_SCHED_LATE"]
    ld = run(row(), rep)
    check("GENERATOR_SCHED_LATE in an overlapped window -> LOAD_NOT_HELD with the flag recorded",
          ld["problems"] == ["LOAD_NOT_HELD"] and ld["window_flags"] == ["GENERATOR_SCHED_LATE"], str(ld["reasons"]))
    rep = report()
    rep["config"].update(webrtc=10, captions=10)
    for w in rep["windows"][1:]:
        w.update(audio_connected_min=10, captions_subscribed_min=10)
    ld = run(row(), rep)
    check("a generator asked for 10 + 10 that held them -> LOAD_NOT_HELD (below step 6's 100 + 100)",
          ld["problems"] == ["LOAD_NOT_HELD"] and "below the 100 step 6 requires" in " ".join(ld["reasons"]), str(ld["reasons"]))
    check("the same with the requirement lowered to 10 + 10 -> HELD",
          run(row(), rep, require={"audio": 10, "captions": 10})["status"] == "HELD")
    rep = report()
    del rep["config"]["captions"]
    check("a report without the asked caption count -> LOAD_NOT_HELD", run(row(), rep)["problems"] == ["LOAD_NOT_HELD"])
    # the first hold window opens when the last patron is launched (19.8 s), before steady (22 s): its minimum holds the last joins
    rep = report(steady=22.0, windows=[window(0, 19.8, "ramp", 0, 0), window(19.8, 79.8, audio=97), window(79.8, 139.8),
                                       window(139.8, 199.8), window(199.8, 210)])
    ld = run(row(launch=30.0, exit_=60.0), rep)
    check("row after steady inside the first hold window, which opened before steady at 97 -> LOAD_NOT_HELD, saying why",
          ld["problems"] == ["LOAD_NOT_HELD"] and "opened before steady_utc" in " ".join(ld["reasons"]), str(ld["reasons"]))
    check("a row started one window after steady -> HELD", run(row(launch=82.0, exit_=120.0), rep)["status"] == "HELD")
    rep = report()
    rep["windows"][2]["flags"] = ["UDP_RCVBUF_ERRORS"]
    ld = run(row(), rep)
    check("UDP_RCVBUF_ERRORS alone is recorded but does not fail the load",
          ld["status"] == "HELD" and ld["window_flags"] == ["UDP_RCVBUF_ERRORS"])


def clock_tests():
    import run as harness_run  # run.py's own engine_utc, as a row records it
    r = row()
    r["engine_utc"] = harness_run.engine_utc(t(30).timestamp(), t(90).timestamp(), 60.0004)
    a, b, basis, _n = lr.row_interval(r)
    check("run.engine_utc parses back to the interval it was given (measured basis)",
          basis == "measured" and abs((a - t(30)).total_seconds()) < 1e-5 and abs((b - t(90)).total_seconds()) < 1e-5,
          f"{r['engine_utc']['launch']} {basis}")
    r = row()
    r["engine_utc"]["basis"] = "monotonic (time.monotonic), harness host"
    ld = run(r)
    check("row interval on the monotonic clock is never compared with wall-clock windows -> LOAD_NOT_COVERED",
          ld["problems"] == ["LOAD_NOT_COVERED"] and ld["row_interval_utc"] is None and "basis" in ld["reasons"][0], str(ld["reasons"]))
    r = row()
    r["engine_utc"]["wall_s"] += 5.0  # NTP stepped the wall clock 5 s during the row
    ld = run(r)
    check("wall clock stepped during the row -> LOAD_NOT_COVERED", ld["problems"] == ["LOAD_NOT_COVERED"]
          and "stepped" in ld["reasons"][0], str(ld["reasons"]))
    r = row()
    r["engine_utc"]["launch"] = t(30).replace(tzinfo=None).isoformat()
    ld = run(r)
    check("a row time without a UTC offset is refused -> LOAD_NOT_COVERED", ld["problems"] == ["LOAD_NOT_COVERED"], str(ld["reasons"]))
    rep = report()
    rep["windows"][1]["start_utc"] = rep["windows"][1]["start_utc"].rstrip("Z")
    try:
        lr.view(rep)
        ok = False
    except ValueError:
        ok = True
    check("a report window time without a UTC offset is refused outright", ok)
    rep = report(gen_host="loadgen-pc", same_host=False, flags=())
    ld = run(row(launch=20.5, exit_=60.0), rep)
    check("two hosts: the row is widened by the assumed skew (1 s), so 0.5 s after steady -> LOAD_NOT_COVERED",
          "LOAD_NOT_COVERED" in ld["problems"] and ld["clock_skew_allowed_s"] == 1.0 and ld["generator_on_row_host"] is False,
          str(ld["reasons"]))
    check("two hosts, 0.5 s after steady, skew assumed 0.2 s -> HELD",
          run(row(launch=20.5, exit_=60.0), rep, skew_cross_s=0.2)["status"] == "HELD")
    check("two hosts, a row well inside -> HELD, and no mismatch (generator elsewhere, target elsewhere)",
          run(row(), rep)["status"] == "HELD")
    # legacy rows: only utc (whole seconds, after the 3 s settle) and durations
    launch, load_s, feed, eof_exit = 30.4, 3.7, 62.0, 0.107
    exit_ = launch + load_s + 0.05 + feed + eof_exit
    utc = t(exit_ + 3.0 + 0.2).replace(microsecond=0)
    r = row()
    del r["engine_utc"]
    r.update(utc=utc.isoformat(), audio_s=60.0, tail_s=2.0, load_s=load_s, eof_to_exit_s=eof_exit, pacing_late_ms_max=3.0)
    a, b, basis, _n = lr.row_interval(r)
    check("legacy row: the inferred interval contains the real one", basis == "inferred" and a <= t(launch) and b >= t(exit_),
          f"{a.time()} <= {t(launch).time()}, {b.time()} >= {t(exit_).time()}")
    check("legacy row: and is not widened by more than 3 s", (t(launch) - a).total_seconds() < 3 and (b - t(exit_)).total_seconds() < 3,
          f"{(t(launch) - a).total_seconds():.2f} {(b - t(exit_)).total_seconds():.2f}")
    r2 = dict(r, utc=utc.replace(tzinfo=None).isoformat())
    check("legacy row whose utc has no offset -> unusable", lr.row_interval(r2)[0] is None)


def mismatch_tests():
    ld = run(row(), report(gen_host="dev-pc", same_host=True))
    check("generator ran on the appliance it loaded, on a host that is not the row's -> LOAD_REPORT_MISMATCH",
          "LOAD_REPORT_MISMATCH" in ld["problems"], str(ld["reasons"]))
    ld = run(row(), report(same_host=False, flags=()))
    check("generator on the row's host, loading another host -> LOAD_REPORT_MISMATCH",
          "LOAD_REPORT_MISMATCH" in ld["problems"], str(ld["reasons"]))
    r = row()
    del r["host"]
    ld = run(r)
    check("row without a host hash: mismatch undetectable, treated as two clocks, and not HELD (LOAD_TARGET_UNVERIFIED)",
          "LOAD_REPORT_MISMATCH" not in ld["problems"] and ld["generator_on_row_host"] is None and ld["clock_skew_allowed_s"] == 1.0
          and ld["problems"] == ["LOAD_TARGET_UNVERIFIED"], str(ld["problems"]))
    # the N100 run: generator on a third machine, harness and appliance on the N100
    rep = report(gen_host="laptop", same_host=False, flags=())
    rep["target"]["base"] = "http://192.168.1.99:8081"
    ld = run(row(), rep, skew_cross_s=0.1)
    check("generator on a third machine, target not an address of the row's host -> LOAD_REPORT_MISMATCH",
          ld["problems"] == ["LOAD_REPORT_MISMATCH"] and ld["target_on_row_host"] is False, str(ld["reasons"]))
    ld = run(row(), report(gen_host="laptop", same_host=False, flags=()), skew_cross_s=0.1)
    check("generator on a third machine, target an address of the row's host -> HELD",
          ld["status"] == "HELD" and ld["target_on_row_host"] is True, str(ld["reasons"]))
    r = row()
    del r["host"]["addr_sha8"]
    ld = run(r, rep, skew_cross_s=0.1)
    check("generator on a third machine, row without host addresses (older rows) -> LOAD_TARGET_UNVERIFIED",
          ld["problems"] == ["LOAD_TARGET_UNVERIFIED"], str(ld["reasons"]))
    rep6 = report(gen_host="laptop", same_host=False, flags=())
    rep6["target"]["base"] = "http://[fe80::1%25eth0]:8081"
    check("an IPv6 target with a zone is compared without it -> HELD", run(row(), rep6, skew_cross_s=0.1)["status"] == "HELD",
          str(run(row(), rep6, skew_cross_s=0.1)["reasons"]))
    rep["target"]["base"] = "http://N100-Box.local:8081"
    check("target named by the row's host's .local name -> HELD", run(row(), rep, skew_cross_s=0.1)["status"] == "HELD")
    rep["target"]["base"] = "http://oab.lan:8081"
    check("target named by another name (maybe an alias) -> LOAD_TARGET_UNVERIFIED",
          run(row(), rep, skew_cross_s=0.1)["problems"] == ["LOAD_TARGET_UNVERIFIED"])
    rep = report(gen_host="laptop", same_host=False, flags=())
    rep["target"]["base"] = "http://127.0.0.1:8081"
    check("a loopback target from another machine is the generator's own host, not the row's -> LOAD_REPORT_MISMATCH",
          run(row(), rep, skew_cross_s=0.1)["problems"] == ["LOAD_REPORT_MISMATCH"])


def attach_tests():
    v = lr.view(report())
    rows = [row(30, 90, run_id="20261214T080000-a"), row(250, 300, run_id="20261214T080000-b"),
            row(400, 460, run_id="20261214T090000-c"), row(400, 460, run_id="20261214T090000-d", load_report_declared="step6.json"),
            row(400, 460, run_id="20261214T100000-e", load_report_declared="report")]
    att = lr.attach(rows, [v])
    check("attach: overlap / same invocation / unrelated / declared-but-absent / declared",
          [h for _v, h in att] == ["overlap", "invocation", None, "missing", "declared"], str([h for _v, h in att]))
    ld = lr.check(rows[1], att[1][0], att[1][1])
    check("a row of the same invocation run after the generator stopped -> LOAD_NOT_COVERED", ld["problems"] == ["LOAD_NOT_COVERED"])
    r = lr.apply(copy.deepcopy(rows[3]), lr.missing(rows[3]))
    check("declared report not given -> LOAD_REPORT_MISSING flag", "LOAD_REPORT_MISSING" in r["flags"] and "HOST_CONTENDED" in r["flags"])
    r = lr.apply(r, lr.check(rows[0], v))
    check("apply replaces earlier LOAD_* flags (rescoring is idempotent)", r["flags"] == ["HOST_CONTENDED"], str(r["flags"]))


def summary_tests():
    held = lr.apply(row(), run(row()))
    rep = report()
    rep["windows"][2]["audio_connected_min"] = 99
    part = lr.apply(row(), run(row(), rep))
    idle = row()
    labels = [lr.mode_label(x) for x in (held, part, idle)]
    check("summary mode labels differ for held, partial and idle rows", len(set(labels)) == 3, str(labels))
    check("held label names the load and the shared host",
          labels[0] == "patron load 100 audio (HI:50,VI-N:50) + 100 captions held, generator on the appliance's host", labels[0])
    check("partial label says NOT VERIFIED and why", "NOT VERIFIED (LOAD_NOT_HELD)" in labels[1], labels[1])
    decl = row(load_report_declared="step6-load.json")
    check("a declared row not yet checked is NOT CHECKED, apart from idle rows",
          lr.unchecked(decl) and "NOT CHECKED" in lr.mode_label(decl) and lr.mode_label(decl) not in labels)
    tab = "\n".join(summarize.load_table([held, part, idle]))
    check("the Patron load table lists checked rows only", tab.count("| eng | 2 |") == 2 and "audio_connected_min 99 < 100" in tab)


if __name__ == "__main__":
    coverage_tests()
    held_tests()
    clock_tests()
    mismatch_tests()
    attach_tests()
    summary_tests()
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    sys.exit(1 if FAILS else 0)
