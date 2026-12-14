// Command patron-loadgen acts as up to N patron phones against a running
// OpenAccessBridge appliance, for D47 Phase 1's "under load" measurement
// (DECISIONS.md D47, BLOCKERS.md B9, spikes/asr/README.md "Running Phase 1 on
// the N100" step 6).
//
// Each simulated patron joins the way a phone that scanned the show's QR code
// does — GET the join URL, keep the oab_session cookie, load the page and its
// assets — and then holds one WebRTC audio peer (/api/audio/ws: offer,
// trickled ICE, the answer relayed through core to media, ICE, DTLS, SRTP) and
// one caption WebSocket (/api/caption/ws). The appliance therefore does the
// per-client work a phone causes and nothing else, up to the D11 cap of its
// profile.
//
// The tool then checks that the clients really receive the result — packets,
// loss, arrival gaps, jitter, the spread of one packet or caption state across
// clients — and reports its OWN CPU, which is never the appliance's. The
// appliance's CPU is read on the appliance (pidstat, /proc).
//
// WHAT IT IS NOT. It judges nothing: the JSON report is read against D47's
// criteria and beside the ASR harness's rows. It never touches the admin
// surface, so it cannot end a show or change a setting. It needs no cap, rate
// limit or security check relaxed; a run that meets one reports it as a
// finding about the appliance. It is a dev tool: not in the Makefile's
// BINARIES, not in the appliance image (internal/invariants checks both).
//
// # Building
//
//	make loadgen                                  # bin/patron-loadgen, static
//	make loadgen GOOS=linux GOARCH=arm64 BIN=out  # for another generator machine
//
// # Running it for step 6 (on the N100)
//
// On the appliance, through its admin listener: the Low-Cost Replacement
// profile (cap 100), a core restart (core.log shows
// profile=low_cost_replacement max_clients=100), the client interface set, and
// ONE show from POST /api/admin/session. Issuing another show ends this one
// for every client, and the tool stops reconnecting when it sees show_ended.
//
// Run the tool on ANOTHER machine on the appliance's patron network, as phones
// are other devices; a wired machine, so that loss can be put on the
// appliance and not on radio. Put the show's join_url in a file of mode 0600,
// so the token is not in ps:
//
//	patron-loadgen --join-url @join.url --webrtc 100 --captions 100 \
//	  --feeds HI:50,VI-N:50 --ramp-per-s 5 --duration 0 --iface <nic> \
//	  --label "N100 step 6, generator on <host>" --out step6-load.json
//
// The generator machine must accept UDP from the appliance on --udp-ports
// (default 20001-29999), and must pass multicast to it: from another machine
// the tool offers mDNS .local host candidates, as phones do (config.mdns =
// "gather"). This has not yet been run at 100 clients against a real media
// process. If pion cannot use mDNS it falls back to plain addresses, which
// shows as "ice:error" in audio.pion_log_counts; check for it.
//
// Start the ASR harness only after the tool prints "steady:". A run that never
// prints it is not a step 6 run. Wait at least one --window (60 s) after the
// harness finishes before Ctrl-C, so the window covering its last row closes
// before the teardown. Then:
//
//   - A harness row counts as under load only if every report window it
//     overlaps shows audio_connected_min and captions_subscribed_min at the
//     target and carries no GENERATOR_* flag, and the hold windows run on
//     for a window past it. The ASR harness checks this after the run:
//     spikes/asr/harness/rescore.py --load-report (load_report.py there).
//   - Record the report with the harness results, the appliance's media.log
//     (its webrtc.peer.connected listeners= lines should reach the feed mix
//     during the ramp; media logs nothing in steady state, so these lines are
//     what shows the log was live), and the appliance processes' CPU and RSS
//     from the appliance itself.
//
// # Running it on one host (dev host only)
//
// Pin both sides at exec time; taskset is inherited by every thread, which a
// Go program cannot do for itself after start:
//
//	taskset -c 0-7  <appliance processes>
//	taskset -c 8-11 patron-loadgen --target ... | --join-url ... --iface eno1 ...
//
// The affinity is read back and recorded (generator.allowed_cpus). The report
// carries SAME_HOST, and UNPINNED_ON_APPLIANCE_HOST when the tool may use every
// CPU. ICE never uses loopback, so both ends meet on a LAN address, but the
// kernel delivers locally: no NIC, switch or radio is involved. On the
// appliance host the tool refuses a --udp-ports range overlapping the
// appliance's 10000-20000, and --core-log (caption delivery delay from core's
// cue-out log lines) is accepted only there, because it needs one clock.
//
// # The report
//
// --out is written atomically at the end, on SIGINT/SIGTERM, and on a fatal
// error after any client started; schema "oab-patron-loadgen/1". It never
// holds the token, caption text, SDP or candidates. Read first: flags and
// flag_notes, the windows (one per --window, each with its _min counts and
// its own flags), audio.joins and captions.joins (every refusal and failure by
// bucket), and generator (its CPU, sched latency, UDP receive errors).
//
// Some figures are derived, not observed, and the report says so:
// audio.srtp_negotiated_derived is worked out from the answer's a=setup line
// and the two profile lists, because pion does not expose the negotiated
// SRTP profile. join_ms.total runs from the WebSocket dial to the first RTP
// packet, not from the offer. cpu_ms_per_client_s divides by audio and caption
// client-seconds together. The cross-client counts (lost_all_clients,
// lost_some_clients, missed_client_packets) can be non-zero while every
// client's own loss is zero; small counts have been seen at join and leave
// edges and have not been traced.
//
// # Known limits
//
//   - No one-way or glass-to-ear delay (D10): RTP carries no capture time.
//   - Opus is not decoded; the TOC byte shows the frame duration (10 ms, D25).
//   - No SSE fallback, so SSE fan-out is not generated.
//   - Caption delivery delay exists only on the appliance host, for cue-outs.
//     It counts cue-outs in languages no client subscribed to as unmatched;
//     use --langs to give every published language subscribers.
//   - The demo caption source changes state about 6 times a minute per
//     language, far below a live transcript, and only in the first part of
//     each 60 s loop; captions.by_language.*.state_changes_per_min shows it.
//   - pion's own warnings are counted by scope (audio.pion_log_counts), not
//     kept, because their text can carry addresses; what they say is unknown.
//
// What has been exercised, all on the dev host (an i7-5820K sharing the host
// with another appliance instance, not the N100), is in JOURNAL.md "A hundred
// phones that are not phones" and spikes/asr/results/loadgen/ (git-ignored).
package main
