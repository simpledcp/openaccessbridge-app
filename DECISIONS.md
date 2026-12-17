# DECISIONS

Every assumption and open-item default, with rationale and a buildplan section
pointer. Items marked **OPEN** in the plan get a safe, configurable default here —
never silently hardcoded as settled.

## Environment / build-host decisions

### D0. Project lives in `/home/libserv-2/captionbridge-app`, not `/home/libserv-2/captionbridge`
The intended project dir `/home/libserv-2/captionbridge` (where `buildplan.md`
and `kickoff.md` were placed) is **root-owned and not writable** by the build
user `libserv-2`, and there is **no passwordless sudo** to chown it (the
`dcpvault-chown` NOPASSWD helper is locked to mount paths). To work autonomously
without blocking, the buildable repo is a self-contained git repo at
`/home/libserv-2/captionbridge-app`, with `buildplan.md`/`kickoff.md` copied in.
**To relocate to the intended path**, an operator can run once:
`sudo chown -R libserv-2:libserv-2 /home/libserv-2/captionbridge && \
 cp -a /home/libserv-2/captionbridge-app/. /home/libserv-2/captionbridge/`.

**These two directory names predate the OpenAccessBridge rename and are
deliberately NOT renamed** (D44). They are facts about a build host this project
does not own, not brand strings: `/home/libserv-2/captionbridge` is root-owned
and cannot be renamed without the sudo D0 says is unavailable, and
`/home/libserv-2/captionbridge-app` is where the working tree actually is. A
rename sweep rewrote both of them once, which turned this record — and the
relocation command above — into instructions naming directories that do not
exist. Anything here that is a PATH stays as it is on disk.

### D1. Local Go toolchain at `/home/libserv-2/go-sdk` (Go 1.26.4)
Go was not installed and there's no passwordless apt. Installed Go 1.26.4 to a
home-dir path and added it to `~/.bashrc`/`~/.profile`. `GOTOOLCHAIN=local` is set
everywhere to avoid surprise network toolchain fetches on an offline appliance
build host.

### D2. Pure-Go SQLite (`modernc.org/sqlite`), no cgo
§3.4 mandates SQLite for config/profiles. Chose the pure-Go driver so the
appliance ships as a single static binary with no libsqlite3 dependency and
cross-compiles cleanly for arm64/amd64. Trade-off: a larger dependency tree
(modernc.*), acceptable for a config-only store.

### D3. Password hashing via stdlib `crypto/pbkdf2` (Go 1.24+)
Avoids an external crypto dependency (`golang.org/x/crypto`). PBKDF2-HMAC-SHA256,
210k iterations (OWASP floor), random per-credential salt, constant-time compare.
Encoded as `pbkdf2-sha256$iter$salt$hash`. (§8.1 "no default creds.")

### D4. Patron + admin UI as static assets via Go `embed`, vanilla JS — no Node build
§3.4 suggests "lightweight; e.g., Preact/Svelte … no SSR." To keep the appliance
dependency-light, fully offline, and CI robust (no `npm install` that needs
network), the SPA is plain HTML/CSS/vanilla-JS embedded into the Go binary with
`embed.FS`. Revisit only if UI complexity demands a framework. (§7, §8.)

### D5. GStreamer media path via `gst-launch-1.0` subprocess behind a seam
The GStreamer **runtime** (1.24.2) + `opusenc`/`audiotestsrc`/`alsasrc`/`level`
plugins are present, but **dev headers (`gstreamer-1.0.pc`) and `webrtcbin` are
not**, and there's no passwordless apt to install them. So `openaccessbridge-media`'s
encoder/transport is an interface (`internal/audio/encode`) with: (a) a pure-Go
synthetic backend for tests, and (b) a GStreamer backend that drives a pipeline
via `gst-launch-1.0` for the synthetic-tone smoke test. The real `webrtcbin` peer
is hardware/lib-gated (see BLOCKERS). The qualifier and channel mapper are pure Go
and fully unit-tested independent of GStreamer. (§3.5, §6.7.)

## OPEN-item defaults (configurable, from buildplan §14)

### D6. ACSP connection-initiation direction → default **Variant A (ACS-initiated)** [OPEN #2, §5.1/§9.1]
OpenAccessBridge opens the outbound TCP connection to the server's ACSP port; return
traffic is admitted by conntrack. This is the plan's "current working assumption."
Encoded as `model.ACSInitiated`, stored per-auditorium (`ACSPInitiation`), and the
firewall manager generates the matching variant. Phase 0A confirms the real
direction per server family; swapping to Variant B is a config change, not a rewrite.

### D7. ACSP transport is PROVISIONAL, modeled from ISDCF notes [OPEN #2, §5.1]
Request names/sequences (Announce, Get New Lease, Update Timeline, Set RPL
Location, Set Output Mode, Terminate Lease), "request interval = half lease," and
"continue output on comms loss until lease expiry" come from public ISDCF notes,
not the licensed standard. The simulator + state machine implement this behind a
clearly-marked seam (`internal/caption/acsp` wire codec) for swap-in of the real
Phase 0A contract. The default ACSP port is **4170** (placeholder), configurable.

### D8. Multi-language default priority [§5.4, OPEN #5 — provisionally resolved]
Order: (1) venue/show-configured default (`AuditoriumProfile.PreferredLanguages`);
(2) browser-language match; (3) first `ClosedCaption` track; (4) first subtitle
track. Validated in Phase 7 UX testing, not an OPEN standards blocker.

### D9. Caption drift/latency budget → **target ≤ 400 ms**, warn at 500 ms [§5.5, OPEN #6]
Within the plan's 250–500 ms working figure. Configurable; measured drift exposed
to diagnostics.

### D10. HI/VI-N latency targets → HI ≤ 150 ms, VI-N ≤ 250 ms (aspirational; measured later) [§6.7, OPEN #10]
Targets used by the latency-estimate plumbing and the dashboard
over-threshold warning. Real glass-to-ear numbers are hardware-gated (Phase 0C/5).

### D11. Concurrent-client caps by profile → 10 / 25 / 50 / 100 [§9.5, OPEN]
Lab / Booth Diagnostic / Patron-Facing / Low-Cost Replacement. Configurable;
enforced by the fan-out backpressure and (later) WebRTC peer admission.

### D12. Secure-context / cert strategy → default **HTTP with tap-to-start**, cert profile configurable [§6.7, OPEN #13]
Default to plain HTTP for receive-only WebRTC playback with a user-gesture
tap-to-start (works in current browsers; loses Wake Lock). The two alternatives
(real cert + local DNS; installed local CA for chain-owned/Loaner devices) are
characterized in Phase 0B and selectable. Hardware-gated to validate.

### D13. First-shippable target profile → **Booth Diagnostic** [§12, OPEN #14]
Per §12.2/§16, Booth Diagnostic is the lowest-risk first product (no
access-equivalence claim). The default profile for a fresh setup is
`booth_diagnostic`; production profiles require completing the setup wizard.

### D14. Module path `github.com/simpledcp/openaccessbridge`
Matches the `simpledcp` git identity on this machine. No repo is pushed yet.

### D15. MXF/track-file unwrap is a PROVISIONAL heuristic; asdcplib is the real path [§5.3]
`internal/caption/resolver/unwrap.go` detects plain XML vs an MXF-wrapped
timed-text track (ST 429-5) and, for MXF, heuristically extracts the contiguous
timed-text XML essence (locate XML root open → last root close). This is enough
for the simulator's synthetic track files and keeps "a track-file-returning
server is a configuration case, not a rewrite." Real ST 429-5 MXF demuxing should
use **asdcplib**, whose source is present on this dev host at
`/home/libserv-2/asdcplib`; wiring it in needs a cgo build (see BLOCKERS B7). The
unwrap stage always exists in the pipeline even when the server returns plain XML.

### D17. verify treats a missing IPv6 forwarding sysctl as SECURE (disabled) [§9.3]
A missing `/proc/sys/net/ipv6/conf/all/forwarding` means IPv6 is disabled at the
kernel (`ipv6.disable=1`) — forwarding is impossible, which is the secure state,
not "forwarding enabled". So a missing IPv6 file → disabled; a missing IPv4
`ip_forward` (which essentially always exists) → fail loud. This avoids a spurious
critical warning on hardened IPv6-off appliances. (Surfaced by the adversarial
verification pass; an unknown/empty firewall profile also conservatively requires
admin isolation rather than failing open.)

### D18. AudioReady requires ≥1 usable stream and NO failed stream [§10.6]
Independent of caption readiness. A configured stream that Failed makes
`audio_ready` false AND raises a loud warning — a failure is surfaced, never
silently tolerated (guardrail #7). No configured audio → `audio_ready` false
(honest: there is none), while captions can still be ready.

### D19. RPL/resolver grammar is PROVISIONAL [§5.3, OPEN #4]
The ST 430-11 RPL element grammar and the resource-locator forms are implemented
from public summaries. The simulator emits the same grammar so parser↔simulator
agree. The pluggable resolver classifies and counts unresolved (vendor-specific)
locator forms by FORM CLASS (never the raw path, which can embed a title) so
coverage grows from real Phase 0A observations.

### D20. Core reconciles the stored configuration into the running system [§3.5, §9.1, §10.5]
Configuration that nothing consumes is not configuration. `openaccessbridge-core`
runs a reconcile pass at startup and every 15 s: it derives the firewall ruleset
from the stored profile + interfaces + allowlist and has the privileged helper
install it, runs the §9.3 verification pass **through that helper** (which can
read the loaded nftables table), pushes the §10.5 auditorium input profile to
the media process, and records the §10.8 result. Audio state is polled every 2 s.
Incomplete configuration (no interfaces or no allowlist) is skipped with a logged
reason rather than sent as a half-formed ruleset.

### D21. Firewall posture is MEASURED, never asserted [§9.3]
Both `verify.Run` call sites supply `verify.NFTRulesetReader()`. The deprecated
caller-asserted `FirewallActive` flag is supplied by neither: "a helper answered a
ping" and "--allow-apply was passed" are not evidence that a default-deny ruleset
is loaded. When core cannot reach the helper it runs the pass locally, where the
`nft` read fails without root — reported as "could not be confirmed", a loud
failure, never a pass. `SystemReadiness.firewall_introspected` tells the dashboard
whether the claim was measured; an active-but-unmeasured claim raises
`firewall_active_not_introspected` rather than the misleading `firewall_inactive`.

### D22. Caption-path warnings are a live SET, cleared by measurement [§8.3, §5.2]
The ACSP machine raises warnings as one-shot events; the dashboard needs the
conditions that are true now. `readiness.CaptionWarnings` holds each raised
warning and drops it only when something MEASURED shows the condition passed: a
status request that pushes the lease deadline back out, a window load that finds
nothing missing and nothing degraded (`resolver.Loader.OnLoadComplete`), a
torn-down link. Nothing expires on a timer, and nothing is cleared by the link
state merely changing shape — the content warnings are raised part-way through
loading a show, before the server has necessarily said which playout is on
screen, so anything inferred from the link state at that moment files them under
the wrong show and drops them unread. For the same reason a warning's link
context is bound from the first state observed AFTER it was raised, not the last
one seen before. Defaults
(`caption_lease_warn_fraction` 0.25, `caption_asset_fetch_timeout_ms` 5000) are
settings, not constants reached by omission; an out-of-range value falls back
loudly.

### D23. §10.5 `last_qualification` is recorded only from a settled verdict [§6.4, §10.8]
Core writes the auditorium's last qualification from the WORST live stream
verdict — a healthy HI feed does not excuse a failed VI-N one — and skips the
pass in which the media plan was just rebuilt, because a verdict read a moment
after the streams restarted describes the restart, not the booth's input. §10.8's
`firewall_profile_version` is recorded only when rules were REALLY installed
(dry-run records nothing), and `audio_device_compat_profile` records the stable
device identity in play; there is no per-device compatibility revision to record
until real qualification data exists (BLOCKER B3).

### D24. A config database from a newer schema is refused, not opened [§10.8]
`config_schema_version` is read and reconciled on open: a fresh database is
stamped, an older one runs the (currently empty) migration path and is
re-stamped, and one written by a NEWER build is refused with a named error rather
than read as if it were ours. An unparsable version is refused too. Silently
misreading configuration is how an appliance comes up in a posture nobody chose.

### D20. WebRTC peer is **Pion** (pure Go), not GStreamer `webrtcbin` [§6.7, supersedes part of D5]
§6.7 names `webrtcbin` as the appliance-side peer, and BLOCKER B4 recorded it as
unreachable: `gst-plugins-bad` and the `gstreamer-1.0.pc` dev headers cannot be
installed without passwordless sudo. That blocker was scoped to ONE
implementation. `github.com/pion/webrtc/v4` is a pure-Go WebRTC stack needing no
dev headers and no cgo, so it clears B4 in software.

**Verified by spike before adopting, both with `CGO_ENABLED=0`:**
- two Pion peers negotiate with `ICEServers: []` — host candidates only, no
  STUN/TURN, as §6.7 requires — with the BROWSER offering and the appliance
  answering, which is the direction `assets/patron.js` already implements, and
  Opus RTP flows over it;
- `gst-launch-1.0 … ! opusenc frame-size=10 audio-type=voice ! rtpopuspay !
  udpsink` emits RTP that `pion/rtp` parses, with the runtime plugins already
  present on this host.

**D5 stands:** GStreamer remains the ENCODER behind the same
`internal/audio/encode` seam. Pion replaces only the transport. The split keeps
the appliance a single static binary with no libgstreamer link-time dependency
(consistent with D2's reasoning for pure-Go SQLite).

**Note on the codec line:** WebRTC signals Opus as `48000/2` by convention even
when the payload is mono. §6.7's "mono per stream" is about the audio content,
not the SDP channel count; declaring 1 channel makes the offer's codec unmatched
and the track never starts. This cost a spike iteration and is worth remembering.

**What this does NOT clear:** B2. Real phones on a real venue AP remain
untested, and the phone-side jitter buffer — §6.7's dominant, least-controllable
latency term — cannot be measured here at all.

### D25. Mapped PCM reaches the encoder on stdin; RTP comes back on loopback UDP [§6.7, §6.5]
The §6.7 spike drove `audiotestsrc` inside GStreamer, but the real source is the
MAPPED output of `internal/audio/pipeline`. The shipped encoder is therefore
`gst-launch-1.0 fdsrc fd=0 ! rawaudioparse … ! opusenc … ! rtpopuspay ! udpsink
host=127.0.0.1`, one per NAMED STREAM, with the appliance writing the mapped
lane in as S16LE and reading RTP back off a loopback socket it bound first.

Why not let GStreamer open the device: §6.5 makes the channel mapper the single
place that decides which captured channel feeds which named stream. A second
mapping inside the pipeline would mean the qualifier's verdict describes a
different lane from the one a patron hears. It also keeps the capture device
behind the pure-Go `capture.Source` seam, where the real ALSA source lands (B3).

Why `rawaudioparse` and `perfect-timestamp=true`: `fdsrc` is a byte stream with
no format, so the caps are stated rather than guessed, and the Opus frames are
timestamped from the SAMPLE COUNT. Without the latter, a short read on the pipe
makes the RTP clock advance unevenly — measured at 360/480/360 ticks before the
fix, exactly 480 after — and an uneven RTP clock is jitter the phone-side buffer
(§6.7's dominant term) has to absorb.

Why loopback UDP rather than a pipe: RTP is a datagram format, the §6.7 spike
proved `pion/rtp` parses what `rtpopuspay` emits over it, and the socket is
bound on 127.0.0.1 before the port is handed to `udpsink` — so the port cannot be
raced, and nothing off this appliance can reach the pre-SRTP media (§9.4). The
reader latches the encoder's source address from the first packet and drops
anything else.

### D26. `encoder_state:"streaming"` is set from counted RTP packets, never from a launched process [§6.6, §6.7]
The state that flips patron availability to available is the one most worth
faking, so it is measured: `pipeline.Stream` reports `streaming` only once
`encode.StreamStats.PacketsOut > 0`. An encoder that starts and emits nothing is
reported `unavailable` after one second (two orders of magnitude of slack on a
10 ms frame), its source unpublished and its subscribers dropped. PCM the encoder
cannot take is counted as dropped frames and logged as a count, never silently
discarded. §8.2's "stream active" reads `yes` only from this measured state.

### D27. The appliance answers with ICE gathering COMPLETE; only the browser trickles [§6.7]
With no STUN and no TURN, the appliance's gathering is an enumeration of its own
interfaces and finishes in milliseconds, so the answer carries every host
candidate and the core→media signaling seam stays a request/response socket with
no push channel. The browser still trickles its candidates in and `AddCandidate`
takes them; pion's default mDNS mode (query-only) is set EXPLICITLY so §6.7's
`*.local` gotcha is a decision rather than an inherited default — the appliance
resolves the browser's mDNS candidates and advertises none of its own.

**Known limit — CLOSED by D28.** pion gathered on every non-loopback interface,
so on a multi-homed box the answer carried docker/VPN addresses. Gathering is now
confined to the configured patron interface; see D28 for what that measured.

### D28. ICE gathering is confined to the configured patron interface, and what a patron was offered is MEASURED [§6.7, §9.1, §8.2]
D27 left pion enumerating every interface. Measured on the build host, the
appliance answered a patron with **16 candidates across 5 networks**: the patron
LAN NIC and its 8 IPv6 privacy addresses, a WireGuard address, BOTH Tailscale
addresses, `docker0`, and a docker bridge.

Two costs, and the first is the one that matters at showtime. ICE tries the pairs
it is given, and a candidate on a network the phone cannot route to does not fail
fast — it fails on a timeout, for every phone in the room, during the ninety
seconds in which an auditorium's patrons all scan the code at once. §6.7 spends
its entire budget on milliseconds. The second is that an SDP answer naming the
venue's overlay subnets is a description of its private topology handed to
anything on the patron LAN. Neither is a local-only violation — there is still no
STUN, no TURN, and nothing leaves the venue — which is exactly why this sat
unfixed: it was invisible.

**The scope is an interface NAME, not an address.** A patron NIC renumbers (DHCP
lease, IPv6 privacy rotation) without becoming a different NIC, and the question
ICE has to answer is which wire, not which address today. It comes from
`config.SettingClientInterface` — the interface the setup wizard already records
— pushed core → media over a new `media.network` message. Deliberately NOT folded
into `media.configure`: that carries the §10.5 AUDIO profile, and correcting a
network setting must not restart the room's audio.

**A missing patron interface is refused, not absorbed.** Gathering with the filter
on an interface that is absent or down yields an answer with no host candidate at
all, which a phone cannot tell apart from a dead network: the patron gets a
spinner and the booth gets nothing. So the interface is re-checked on every
answer — it is a physical thing that can be unplugged between one patron and the
next — and a fault is returned by name and raised as a critical dashboard warning.

**Three separate facts, and the dashboard shows all three.** Configured (an
operator chose one), in force (the filter is installed and the interface is
usable), and — the only measurement of the three — the interfaces that appeared
in the last answer this appliance actually emitted. They are reported separately
because a disagreement between them is precisely the bug worth seeing, and
because deriving the third from the first is how a broken appliance would look
identical to a working one. An appliance nobody has joined yet reports "nothing
offered to measure" rather than a verdict on an offer that was never made.

**Not confined is a legitimate state.** An appliance whose setup wizard has not
run gathers on everything, as before, and says so on the dashboard with the
networks named. Silence there would let the mechanism's existence read as
confinement.


### D29. The QR encoder is in-tree and pure Go, and it is verified against implementations that are not ours [§10.4, §7.2, §9.5]
§7.2 wants a per-show QR so a patron joins in one scan. Two earlier passes
declined to render one, and the recorded reason was right: a QR is an artifact
nobody on the build team can read, so a bitmap with a bug in it looks exactly
like a bitmap without one — square, three corners, and a silent failure at the
auditorium door in a patron's hands. Shipping one unverified would have been a
fabricated result.

**Why in-tree rather than a module.** The appliance ships as one static binary
with no cgo (D2, D4) and is deliberately offline. QR Model 2 is a closed, frozen,
fully specified format that will never need updating, so the choice was a few
hundred lines of arithmetic against a permanent supply-chain surface on a box
whose whole security posture is that nothing reaches it.

**How the objection was answered rather than waived.** Nothing in
`internal/qr` is checked against our own reading of ISO/IEC 18004:

- Every module of every symbol is compared against references from
  **python-qrcode**, an unrelated implementation — across all 8 data masks for a
  corpus of boundary cases, and across **all 160 version/correction-level
  combinations at their exact byte capacity**, so the spec tables are pinned
  rather than spot-checked. The capacities themselves come from bisecting the
  oracle, not from copying the table under test.
- Every reference was decoded by **zxing-cpp**, the C++ ZXing engine behind a
  great many phone scanner apps, which had to return the exact payload before the
  fixture was committed.
- `make qr-verify` decodes the **PNGs this appliance actually serves**, at the
  scales it serves them, with the same decoder. 42/42 at the time of writing.
  It lives outside CI because CI has no Python and must not need any; the
  committed fixtures carry the load there.

**Fixtures are indexed by MASK, and that is a finding, not a detail.**
Implementations genuinely disagree about which of the eight data masks to pick,
because the penalty rules rest on things the standard leaves open — whether the
quiet zone supplies the light margin for a finder-lookalike at the symbol edge,
and whether the format information is in place while masks are scored
(python-qrcode blanks it; ZXing and Nayuki do not). None of it affects
readability: the chosen mask is recorded in the format information, so a scanner
reads our answer rather than reproducing our reasoning. So the fixtures pin all
eight masks, and the guarantee is that WHATEVER mask is chosen, the output is
byte-identical to a symbol an independent decoder has already read.

**A third implementation was needed to settle the first disagreement.** The first
fixtures came from segno, and our encoder disagreed with it on every case, always
in the padding, always by one codeword. segno's `write_padding_bits` extends by
`8 - (length % 8)` with no outer `% 8`, so a bit stream that already ends on a
codeword boundary — which in byte mode it always does — gets an extra `0x00`.
ISO §7.4.10, quoted verbatim in segno's own docstring directly above that line,
adds padding bits only when the stream does NOT end on a boundary. python-qrcode
agrees with this package module-for-module and disagrees with segno by 146
modules on the same input. Two implementations and the spec text against one.
The deviation is harmless — both symbols decode — but the episode is why the
generator names three implementations instead of trusting one.

**ECC level M by default.** Not because more correction is worse, but because a
higher level needs a higher version, which means more and smaller modules at a
given printed size — and what defeats scans at a cinema door is small modules in
bad light, not codeword corruption. A typical §10.4 join URL is 53x53 modules at
M and 61x61 at Q.

**The physical size is computed, not guessed.** `RecommendedPrintWidthMM` derives
a minimum card width from the symbol actually being printed (0.8 mm per module),
because a longer join URL means a larger version, more modules, and a card that
must be physically BIGGER — a relationship that is invisible on a screen and is
exactly where a booth would get it wrong. The admin page prints that number
beside the code.

**What this does NOT clear: B2.** No phone camera, no venue lighting, no lobby.
Local decoding by a scanner library is not a patron scanning a printed card in a
dark foyer, and nothing on the operator surface claims otherwise.

### D30. A pre-show check has three states, and the ones only a person can do are never recorded [§11.5, §8.1, §9.3]
§11.5 asks for two things, and the second is the one usually skipped: "Codify a
staff pre-show checklist with explicit pass/fail … Crucially, define **what staff
do when a check fails** before a show — readiness checks are only useful if
they're tied to a procedure." So every item on the sheet carries a REMEDY. An
item without one is a fact about the appliance, not a checklist item, and it does
not belong on a page consulted ninety seconds before a house opens.

**Three states, not two.** `pass`, `fail`, `not checked`, and `cannot be checked
here` — the last two are different and lead a booth to do different things.
"Nothing read the firewall ruleset" (D17) is not a failure and is certainly not a
pass; "no glass-to-ear latency has ever been measured on this appliance" is
structural and will not change by trying again. A blocking item that was never
run counts against the appliance's verdict exactly as a failure does, because the
entire purpose of the third state is that "we did not look" must not buy the same
silence as "we looked and it was fine".

**Staff steps are printed and never recorded.** Three items on the sheet can only
be answered by a person: loading the patron page FROM A SEAT rather than at the
rack (§9.5's RF-reality failure), confirming the admin surface is unreachable
from the patron SSID (the appliance can answer for its BINDING, not for what the
network permits), and the loaner kit. The appliance prints the step and the pass
criterion and stores nothing about whether it was done.

That is a deliberate refusal, not a missing feature. A tick box the appliance
cannot verify, stored and shown back later, is indistinguishable from a
measurement and ages far worse — last week's tick would sit on tonight's page.
This repo has already shipped exactly that bug once, in the §10.8 readiness stamp
written by pressing "Complete" rather than by a check that ran. So
`StaffStepsOutstanding` is always the full count of staff items, and the sheet
says in words that the appliance does not know whether they were done.

**There is no single "ready" verdict.** `ApplianceReady` is named for what it
covers. The appliance can answer for its own state; it cannot see the seats, the
SSID list or the loaner drawer, and one composite boolean would let the half it
knows vouch for the half it does not.

**Two representations, and the plain-text one is the deliverable.** A checklist
that exists only in a browser is not a procedure. `/api/admin/preshow?format=text`
prints a wrapped, fixed-width sheet for a booth binder, with the remedy set under
each item that is not passing — and only those, because a sheet that repeats an
instruction under all sixteen lines is one nobody reads to the bottom. It is
readable when the appliance is the thing that is broken.

**Derived from the dashboard verdict, not beside it.** The checklist reads
`model.SystemReadiness` — the same account of itself the operator is looking at —
rather than re-deriving from `readiness.Inputs`. A parallel derivation could
disagree with the page, and two truths on one screen is worse than either.

### D31. Support mode is a WINDOW with a deadline, not a flag — and a window is not a connection [§9.4, §9.1]
§9.4: "Off by default. When enabled by an admin it is outbound-only,
time-limited, and audited, and visibly indicated. It is the only re-entry path
once SSH is disabled." That last sentence is what makes this the one feature in
the product whose failure mode is a permanent way in, so the design is shaped
around the failure rather than the feature.

**What existed before was a boolean.** `support_mode` was a settings key the
dashboard read and nothing wrote. A persisted boolean cannot carry a deadline: set
once, it stays set, which is precisely the permanent re-entry path §9.4's time
limit exists to prevent. Startup now CLEARS a stored `support_mode = true` — it
grants no window and no rule, and leaving it set would tell a future reader that
support mode is on.

**Opening a session opens exactly one outbound rule.** The output chain is
`policy drop`, so this is real: `oif <iface> ip daddr <host> tcp dport <port>
accept`, in the OUTPUT chain and nowhere else. Return traffic is admitted by the
established/related rule, exactly as Variant A's ACSP replies are. An inbound
accept would turn "outbound-only" into a listening port on an appliance whose SSH
is deliberately off, which is the thing support mode replaces.

**A partially configured endpoint is refused, never rendered.** The only two ways
to render a window with no address are a bare `oif <iface> accept` — an
unrestricted egress hole opened by a support switch — and silence, which reports
a window that permits nothing. The host must be a literal IP, not a name: resolving
one would need DNS from an appliance whose §9.1 checks exist to detect DNS leaks,
and a name that resolves differently tomorrow is a rule that quietly changes what
it permits.

**Time-limited means the appliance closes it.** An absolute deadline, clamped to
four hours whatever is requested, enforced by a timer AND re-checked on every
read so no caller can see a window the deadline has already closed. Opening and
closing signal the supervisor to reconcile immediately rather than at the next
posture pass: the deadline is the promise, and a rule that lingers past it breaks
it. It does NOT survive a restart — a window that came back after a boot would
outlive the person who opened it and the reason they gave.

**Audited, and the audit is a precondition.** If the trail cannot record the
session, the window does not open: an audited feature whose audit failed is an
unaudited feature. The operator's REASON is required — an audit entry without one
is a timestamp — and it is stored locally and NEVER logged, because it is free
text that could contain anything (§9.4). Its length is logged, so a trail of
empty reasons is visible without the text travelling. The grantee is hashed.

**A window is not a connection, and that is a field rather than a sentence.**
This appliance has no tunnel client and no support endpoint of its own. It
permits an outbound destination; it does not dial one. `TunnelEstablished` is
present on every response and is always false in this build, so nothing can
quietly start reading "a support session is open" as "a support engineer is on
the box" — and the dashboard renders that field rather than asserting it.

### D31a. The nftables ruleset REPLACES its table rather than adding to it [§9.1, §9.3]
Found while building D31, and it predates it. `nft -f` on a table definition has
implicit `add` semantics: applied at a table that already exists it appends every
rule again and leaves whatever was there before. The generated script had no
flush and no delete.

The consequence is not duplicate lines. It is that **a configuration change could
not remove a rule**: the previous cinema server's allow rule would survive the
address being corrected, and the admin-on-patron-interface rule would survive a
switch from Booth Diagnostic to a production profile. The stricter posture would
be applied, the looser one would still be accepting packets, and introspection
would find the expected rules present and report the posture verified.

Generate now emits `table inet openaccessbridge` (creating it if absent, so the
delete cannot fail on a fresh boot) followed by `delete table inet openaccessbridge`
before the definition. Both land inside the same `nft -f` transaction, so there
is no instant in which the appliance has no table and therefore no default-deny.

**Not demonstrated on a live ruleset here.** Applying nftables needs root (B5)
and this host has user namespaces disabled, so the behaviour is established from
nft's documented semantics and the fix is asserted in the generated text. It
should be confirmed against a real ruleset the first time the helper runs as root
on an appliance.

### D32. The appliance verifies updates and can never sign them; "verified" and "installable" are separate answers [§9.4, §4.3]
§9.4: "The primary update path is signed and offline-capable … verified against a
key held in the TPM/secure storage on the hardened tier … A/B partitions for
atomic updates with automatic rollback on failed boot/health-check, so a bad
update never bricks a booth appliance."

**The appliance holds public keys only.** There is no field, no setting and no
code path for a private key anywhere in the tree, and an invariant test asserts
that across the whole update path — `ed25519.Sign`, `ed25519.PrivateKey` and
`ed25519.GenerateKey` may not appear in any of it. An appliance that could sign
an update it would then accept is one whose compromise is permanent: one write to
its trust store and every future update is whatever the attacker wants.

**The trusted key never comes from the bundle.** The manifest NAMES a key id; the
key itself must already be in the appliance's store. A bundle checked against a
key it carries verifies perfectly and proves nothing, which is the commonest way
a signed update path turns out not to be one. A bundle naming a key this
appliance does not hold is refused by name, so an operator is told which key was
wanted rather than "bad signature".

**The signature covers the bytes that arrived.** Verification is over the exact
manifest bytes, not a re-serialisation of the parsed struct. Re-encoding would
tie the appliance to one JSON encoder's field order and spacing: a signer written
in another language would produce bundles this appliance rejected, reported as
"bad signature" — the same words a tampered bundle gets. Being unable to tell a
mis-encoded bundle from a hostile one is the fault worth avoiding. (This is a
correction: the first version of that comment claimed re-serialisation would let
a signature pass over unsigned content. It would not — a canonical re-encoding of
the parsed struct cannot change meaning. The mutation pass caught the claim being
untestable, and both the comment and the test were fixed.)

**Ordering is an integer, not a version string.** Is "1.10" newer than "1.9"?
The release process owns a monotonic build number and the appliance compares
that. A downgrade or a re-install is REFUSED unless an operator explicitly asks:
a downgrade re-introduces every fault the newer build fixed, and re-installing
the current build is the shape a replay takes on an offline path.

**Rollback is real only because the NEW image confirms itself.** `ConfirmHealthy`
takes the running slot as a parameter and refuses if it is not the staged one, so
the old image cannot bless the new one. An updater that marks its own work
healthy has an automatic rollback that can only fire when nothing ran at all —
and the failure worth catching is the update that boots, comes up, and cannot
reach the cinema server. Attempts are counted BEFORE the boot, so an image that
hangs instantly still exhausts its tries; the limit is three rather than one,
because a single failed boot can be a power cut and rolling back a good update
because someone switched the rack off is its own outage.

**Verified is not installable, and they are separate fields.** This image has no
A/B slots (BLOCKERS B8), so a bundle can be perfectly valid and still not
installable here. `VerifyResult.Installable` and `Report.ABSupported` carry that
separately all the way to the dashboard, which renders both. Collapsing them
would let "this bundle is good" read as "this update can be applied", and a booth
would wait for something that is never going to happen.

**Cloud update is not built at all.** §9.4 makes it "optional and outbound-only",
and nothing here reaches the network for an update. If it is ever built it should
reuse D31's support-window shape rather than adding a second egress path.

### D33. The encode-path latency estimate is ONE accumulation, and it got smaller [§6.7, §11.4]
`pipeline.EncoderPathLatencyMS` returned capture period + Opus frame, which at
the shipped settings (a 10 ms capture period feeding 10 ms Opus frames) claimed
20 ms. Those are the same wait. The captured block is handed straight to the
encoder and becomes exactly one Opus frame; nothing accumulates twice. §11.4
measured the whole appliance-side path at ~10.7 ms — 10 ms of framing plus 651 µs
of measured transit — and was the first thing able to say so.

The estimate is now the smallest whole number of capture periods that holds at
least one Opus frame: 10/10 → 10, 5/10 → 10, 20/10 → 20, 7/10 → **14** (a period
that does not divide the frame costs a whole extra block, which is why this is a
ceiling and not a `max`).

**It got smaller, and that is the point.** The previous pass left this alone
because it "errs conservative". It does not: it was wrong, and a latency budget
padded by a term that does not exist misdirects effort away from the terms that
do. §15 names HI latency as the plan's largest risk, and §11.4 has since shown
that essentially all of it lives on the phone side.

Deliberately still excluded, and stated in the code: the measured transit (a
measurement does not belong in a structural estimate), the analysis tap (it runs
beside the delivery path, §6.1), and everything off the appliance — Wi-Fi, the
phone jitter buffer, phone output. `LatencyMeasured` stays false.

### D34. A two-device room is representable, and a pairing is built one device at a time [§6.5, §10.5]
§6.5 lists "Multiple USB inputs: Device A = HI, Device B = VI-N" as a supported
mapping. The mapper implemented it and the wizard offered it — and then
`AuditoriumProfile` had one `input_device_id` to save it into, so a venue wired
that way could not be configured at all.

`StreamDevices map[StreamType]string` holds the per-stream assignment, and
`ValidateInputs` refuses the three ways it can be recorded wrongly: a stream with
no device (nothing feeds it, and a patron selecting that feed hears silence);
both streams on one device (that is a channel mapping, and recording it as a
pairing hides which channel each stream takes); and per-stream devices on a
single-device mapping (they would be ignored and the room would run on a mapping
nobody chose).

**The wizard's refusal to run the multi-device plan against one device STAYS**,
because it was right: it would report both feeds as measured when only one was
opened. A pairing is instead built one device at a time, each with a
single-stream mapping and `part_of_pairing`, and the response says which stream
is still unassigned — silence there is how the second device gets forgotten. A
subsequent single-device save clears the pairing, so no stale per-stream device
can survive into a room that no longer has one.

The media process checks EVERY device the profile names against its capture
backend, not just the first: a pairing naming one synthetic and one real device
would otherwise have had half of it served by a tone under the real device's
identity — the same fabrication the single-device refusal exists to prevent. The
hardware refusal itself is unchanged (B3/B4).

### D35. The appliance stores the patron Wi-Fi passphrase, and the Wi-Fi code is a SECOND code [§9.5, §9.4]
§9.5: "QR onboarding carries SSID + password + URL where the platform allows, so
a patron joins the network and the page in one scan." That requirement was
recorded as not built because it turns on a question this project takes
seriously: should the appliance hold a network credential at all?

**It should, and the reason is what kind of credential it is.** A patron
network's passphrase is handed to every person in the auditorium and printed on a
sign in the lobby. It is not a secret in the security sense; it is a shared
access token for a deliberately untrusted BYOD network the appliance does not
even operate (§9.5's "dedicated external AP"). Refusing to store it would block a
stated requirement in order to protect something that is, by design, public.

What it IS is a credential this appliance did not previously hold, so it gets the
handling one deserves: never logged (the logger already redacts fields named
`password`, and a test proves the value does not reach a log under an innocuous
field name either), never returned in the status document a dashboard polls —
which reports `password_set` rather than the value — never served on the patron
listener, and cleared when the network is cleared, so no passphrase outlives the
network it belonged to.

**One QR cannot be both a network join and a URL.** `WIFI:` is a distinct grammar
that phones hand to their Wi-Fi settings. So this is a SECOND code, printed
beside the show's: network first, page second. §9.5's "in one scan" is really "in
one scan each", and saying so is better than shipping a code that does neither.

**Two escaping decisions, and both were settled by cross-checking rather than by
reasoning.** The format is de facto (ZXing's), not a standard.

  - The COMMA is not escaped. The first implementation escaped it, reasoning from
    the related MECARD contact grammar where it is a separator. It is not a field
    terminator here, and an unnecessary escape is the more dangerous error: a
    parser that does not strip it hands the phone a passphrase containing a
    literal backslash and the join fails. An independent implementation agreed
    with ZXing and not with us.
  - An all-hexadecimal value is NOT quoted, and is FLAGGED instead. ZXing's
    documentation says to quote it so a scanner does not read the hex as raw
    bytes — but quoting is the same gamble pointed the other way, since a parser
    that does not strip the quotes puts literal quote marks in the passphrase.
    Both readings break for somebody and neither can be tested here (no phones,
    B2). So the appliance reports the ambiguity to the one party who can remove
    it: the venue, by changing one character. Guessing silently on a patron's
    behalf is the only option that helps nobody.

### D36. Three defects a spec-vs-code audit found in shipped behaviour, and what they had in common [§7.2, §8.5, §9.1, §6.7]
A fresh audit of every buildplan section against the tree produced 39 confirmed
gaps. Three of them broke behaviour that was already shipped and looked correct,
and all three shared a shape: the code was right and its CONFIGURATION was
unreachable, so the fault only existed on a real installation.

**The QR pointed every patron's phone at itself.** `joinURL` derived the patron
address from the ADMIN request's `Host` when the patron bind was a wildcard. The
shipped unit binds `--patron-bind=0.0.0.0:80 --admin-bind=127.0.0.1:8443`, so on
any real appliance that Host is `127.0.0.1` — and the QR encoded
`http://127.0.0.1:80/accessibility?t=…`. It scanned perfectly. Nobody would have
looked for a fault, because the scan worked.

The address now comes from the §9.1 CLIENT INTERFACE — the patron LAN by
definition, and the same interface D28 confines ICE gathering to — falling back
to the admin Host only when it is not loopback. When no address can be
determined there is NO join URL and NO QR, with the reason on the operator's
screen: a code that scans and goes nowhere is worse than no code.

**Patron media landed outside the ports the firewall opens.** §9.1's ruleset
opens `iif <client> udp dport 10000-20000 accept`, and nothing constrained pion,
which bound to whatever ephemeral ports the kernel gave it (typically
32768-60999). On a real appliance with the ruleset loaded as root, the phone's
inbound connectivity checks arrive on ports the input chain drops; audio worked
here only because no ruleset is ever loaded without root (B5). The peer now sets
`SetEphemeralUDPPortRange` from constants an invariant test holds equal to
`firewall.DefaultWebRTCPortRange` — the two halves live in different packages and
nothing but that assertion connects them.

**Every screen in a multiplex told its patrons the same room name.** The
auditorium name came only from `--auditorium`, whose default is "Auditorium 1",
and the shipped systemd unit passes no such flag. §8.5 puts the room name on the
patron page precisely so a patron or passing staff member can catch a wrong-room
join — and it would have read "Auditorium 1" in every room. It is now a stored
setting the wizard writes and the page resolves PER REQUEST (so naming a room
needs no restart), the flag is a development fallback used only when explicitly
passed, and an unnamed appliance shows NO name and fails a blocking pre-show
check. A wrong name that looks right is worse than none.

**What they have in common is the lesson.** Each was reachable only through the
configuration a real install produces, and each was invisible on this host —
because the developer path passes the flag, reaches admin over a real address,
and never loads a ruleset. That is the same class as the three
readers-without-writers the previous review found, and it is now the thing to
look for first: not "is the code right" but "is the code reachable, with the
values a real installation has".

### D37. The SSH row is MEASURED from a listening socket, and an unmeasured one is neither answer [§9.1, §9.3]
The §9.3 row an operator reads as "SSH disabled" was derived from the config
setting `ssh_enabled` — which nothing in the tree ever wrote. Absent, it read
false, `checkSSH` returned correct, and the dashboard printed "SSH disabled:
yes". On an appliance where sshd was genuinely running it said the opposite of
the truth, with no warning. That is fail-WRONG on a security row, and it is
exactly the defect the firewall row had already fixed (D17).

**Demonstrated, not argued.** This build host runs sshd. The pre-fix binary,
built from the same tree and run against the same machine, reports
`ssh_disabled: true` and no warnings. The fixed one reports
`ssh_disabled: false`, `ssh_introspected: true`, `ssh_network_reachable: true`
and raises `ssh_enabled_outside_support`.

**What is measured: a listening socket.** Not a unit file and not a process
name. The question §9.1 is asking is "is there a way in", and a disabled unit
with a running daemon is still a way in while an enabled unit that failed to
start is not. `/proc/net/tcp` and `/proc/net/tcp6` are readable without
privilege, so — unlike the ruleset — this row is answerable by core's fallback
pass exactly as well as by the privileged helper.

**Loopback is distinguished from a network.** §9.2 permits local SSH in the Lab
profile, and an appliance reachable only from its own console is not the
re-entry path §9.4 replaces. The measurement carries both facts.

**An unmeasured state is neither answer.** If the tables cannot be read, the row
is `ssh_introspected: false`, `SSHCorrect` is false regardless of profile, and a
distinct `ssh_state_not_verified` warning is raised — never
`ssh_enabled_outside_support`, because asserting SSH is OPEN on no evidence is
the mirror image of the defect this replaced. A mutation found that the guard
making `SSHCorrect` depend on introspection is load-bearing ONLY on profiles
that permit SSH (elsewhere the profile rule already fails), which is precisely
where an unmeasured state is most dangerous; there is now a test for that case.

### D38. §8.5's wrong-room guard ran on half its input, and the half it had is the one a server may not announce [§8.5, §10.5, §7.2]
§8.5 pins two facts per auditorium — the expected server fingerprint and the
expected screen name — and warns loudly when the connected server matches
neither. The setup wizard collected the screen name. The §10.5 record stored it.
`internal/caption/acsp` implemented the comparison. The simulator exercised it.
And `cmd/openaccessbridge-core` passed only the fingerprint, so on a real install
the guard an installer had just configured did nothing with the field they
filled in.

**It is the worse half to lose.** What a cinema server announces as a fingerprint
is a Phase 0A finding (B1) — unknown until someone captures a real session — so
the screen name is the only pin an operator can actually set today. Unwired, a
server announcing "Screen 7" against a pin of "Auditorium 3" reported identity
`unpinned`: not a mismatch, not a match, but "nothing was pinned" — while the
wizard's field was full.

Both halves are now passed, both are settable in the wizard (the fingerprint
field was missing from it entirely), and an invariant asserts each literal
reaches the machine.

**The port label is a STAFF step, because an appliance cannot see a cable.**
§8.5 also asks to "tie the auditorium profile to the physical port label so a
re-cabling that swaps rooms is caught at setup, not mid-show". The honest form is
the §11.5 pattern: the sheet prints the label the installer recorded and asks a
person to confirm the rack matches. With no label recorded it says there is
nothing to check against, rather than printing an empty instruction — an
unrecorded label is itself the finding.

### D39. §9.4's sanctioned debug capture needed a door, because the alternative to a bounded path is an unbounded one [§9.4, §8.3]
`internal/logging/debugcapture` implemented every constraint §9.4 asks for —
explicit, admin-only, time-limited, size-limited, tmpfs-only, self-deleting on a
timer and on reboot, audited without content — and had no production caller. So
the sanctioned way to capture caption text or audio for a support case did not
exist on any surface.

**That is worse than a missing feature.** §9.4 does not forbid capturing content;
it forbids capturing it casually, and offers this as the trade. A support
engineer who cannot capture evidence the sanctioned way does not stop needing
evidence — they add a log line, or ask a booth to film the screen with a phone.
None of those is bounded, admin-only, time-limited, visible on the dashboard, or
deleted afterwards. Withholding the safe path does not prevent the act; it just
removes every constraint from it.

It now has an admin route, a sink on the unit's tmpfs (with `RequireTmpfs: true`,
so a capture cannot quietly write content to the persistent filesystem and breach
guardrail #5), a sweeper, and — the half that was equally missing — §8.3's
"debug capture active" alert is finally CONSUMED: the manager produced those
warnings and nothing read them, so a running capture could not be visibly
indicated however loudly it was configured.

### D40. The caption path tells a patron what is happening, and ERROR stays collapsed into DISCONNECTED [§5.2, §5.4, §5.6, §7.2]
Four faults, all the same failure from a seat: the appliance knew something and
the patron could not tell.

**An uncaptioned segment went blank.** The fan-out has always sent
`language_available:false` — with a comment saying "a blank caption area forever
is exactly the silent degradation guardrail #7 forbids" — and `patron.js` never
read the field. On an uncaptioned reel between captioned reels, the exact case
§5.2 item 5 was written for, a deaf patron saw an empty black box and nothing
else. From a seat, mid-show, that is indistinguishable from a phone that has
stopped working, and it is the judgement they are left to make. The page now
shows "No captions for this part of the program" — copy that already existed for
a different case — and checks it BEFORE the link status, because during an
uncaptioned segment the link is legitimately "active": nothing is wrong, there is
simply nothing to show, and that is a different thing to say.

**A subtitle track was presented as captions.** `caption_grade` was on the wire
and unread. §5.4 asks for this because a subtitle track carries dialogue while a
caption-grade track carries speaker names, sound effects and music cues — the
information a deaf patron is relying on. The page now names it and says what is
missing. A caption-grade track shows NOTHING: a note on every show would be read
by nobody.

**A listening patron read "Connecting…" for the whole show.** §7.2's connection
indicator was driven only by the caption transport, and `/listen` opens no
caption transport at all — so sound came out of the headphones while the status
light said connecting. Wrong in the reassuring direction, on the one element a
patron checks when they think something is broken. The audio path now owns the
indicator on audio-only routes and ONLY there: on a combined route the caption
transport stays the authority, because audio reporting "Connected" while the
caption socket is reconnecting would tell a deaf patron their captions are fine
at the moment they are not.

**A playlist that would not load produced one log line.** No state change, no
warning, nothing on the dashboard — and the next PlayPlaying advanced to PLAYING
without checking that anything had been loaded, so the patron was shown "active"
over a blank area. There is now a distinct `caption_rpl_unavailable` warning
(separate from a missing track file inside a playlist that DID load: different
fault, different remedy), and PLAYING with no playlist is no longer reported to a
patron as working captions.

**ERROR stays unreachable, deliberately, and that is now written down.** §5.2
lists ERROR as a state and no code assigns it, which the audit reported as a gap.
It is not one. The supervisor already routes every transport-class fault to
DISCONNECTED and re-runs the connection sequence — "one recovery route, not two"
— and `model.CaptionLinkState` documents ERROR as "a fault the link cannot carry
on from", reporting the server as NOT CONNECTED. An unfetchable playlist is not
that: the link is fine and the next Set RPL may well succeed. Entering ERROR for
it would send a tech to check cables for a fault in the DCP. The real defect was
the silence, not the missing state, and the collapse is a deliberate choice that
was simply never recorded.

### D41. §12.4's operational requirements were flags nothing read, and one of them is a record rather than a check [§12.4, §9.2, §1.3]
The Low-Cost Accessibility Replacement profile carries the strongest operational
requirements in the plan — mandatory audio calibration, mandatory signal-health
monitoring, and shipping only after the Phase 9 operational/legal review —
because it is the profile for venues running OpenAccessBridge **in lieu of** a
professional receiver system. `RequireCalibration`, `RequireSignalHealth`,
`RequireClearErrorStates` and `RequiresPhase9Review` were all set on the profile
and read by nothing except the profile's own test. An operator could select it
with none of them met.

**They are enforced as CRITICAL warnings, deliberately, because that is the
mechanism that already exists.** `internal/web`'s setup gate blocks on any
critical warning, so one derivation stops an installer declaring setup complete,
shows on the dashboard, and blocks the §11.5 sheet. Inventing a second definition
of "ready" for this would have been the mistake the checklist pass already
avoided once.

**The calibration evidence is a MEASUREMENT, not a configured profile.** An
auditorium can be fully set up — device, mapping, server, port label — without
anyone ever having measured the input, and that appliance is precisely the one
this requirement is about. The evidence is §10.5's `last_qualification`, which is
usable here only because the calibration lane REFUSES to write it for a run
against the synthetic stand-in or a run that measured nothing. An earlier
honesty pass created the property that makes this checkable.

**The Phase 9 review is a RECORD and says so.** This appliance cannot verify that
an operational and legal review happened — it is an organisational fact about a
venue. So it stores the operator's own reference (ticket, date, signatory) and
every surface states plainly that it is a record rather than a check. That is a
deliberate departure from D30's refusal to store staff attestations, and the
distinction is staleness: a per-show tick the appliance cannot verify ages badly
between shows, while a Phase 9 review is a one-time event with a reference that
a later reviewer actually needs to find. What recording it prevents is the claim
going unmade — without somewhere to put it, the profile that replaces a
professional receiver system could be selected by anyone, silently, with nothing
anywhere saying it had been considered.

`RequireClearErrorStates` is deliberately NOT given a runtime gate: it is a
property of the code (§7.2's patron copy), not of a running appliance, and the
patron-truth pass (D40) is what actually satisfies it.

### D42. The diagnostics §10.3, §10.8 and §9.4 specify, actually produced [§5.5, §9.4, §10.3, §10.8]
Three fields and one event that the plan names and the appliance never wrote.
Each is the same kind of loss: not a broken feature, but a question a tech cannot
answer at the moment something breaks.

**`last_timeline_anchor_monotonic_ns` was declared and never assigned.** §5.5's
whole design is predicting playback position from a monotonic clock and
re-anchoring on the server's timeline, and the one diagnostic that says WHEN the
timeline last got a fix read 0 on every appliance. Zero is also the value for
"never anchored", so the field could not tell a running show from a dead one. It
now comes from the controller's REFERENCE engine, for the same reason §8.2's
timeline row does: that is the engine the server's transport actually drives.
The per-language content engines only exist once reels have loaded, so reading
the anchor from them would report "never anchored" for every show between the
first Update Timeline and the first loaded language — precisely the window
someone investigating a slow start is looking at.

**`caption.timeline.anchor_updated` is in §9.4's minimum event set and nothing
emitted it.** After a "captions are drifting" report there was no record of
whether the server kept re-anchoring, or by how much the local prediction was out
each time. §5.5 is built on re-anchoring; this was its missing half. The event
carries the timeline position, the drift and the play state — timeline values,
never content: a position says where the film is, not what anyone said.

**Two of §10.8's four compatibility revisions were never written.** §10.8 exists
to answer "what changed since this last worked?", and a tech comparing a working
appliance with a broken one saw the schema and the firewall and nothing about the
hardware or the server family. Both are now written, and both are EMPTY when
unknown rather than filled with a plausible default — a revision string nobody
set compares EQUAL between two appliances that differ, which is worse than an
obviously absent field. The hardware revision is built from OBSERVED devices
rather than configuration, because the question it answers is "did the hardware
change" and a stored device id that no longer matches what is plugged in is the
case being chased; it is order-independent, so a poll cannot look like a change;
and the record only ever overwrites these fields with a non-empty value, so the
last known hardware survives the media process going away — which is exactly the
outage a tech is debugging.

**A latent crash fell out of it.** `stateLocked()` called `m.ctrl.MaxDriftMS()`
unguarded while the machine guards for a nil controller everywhere it drives
content. `State()` on a machine built without one panicked, latently, because
every existing caller happened to supply a controller. Asking a second question
of the same field is what surfaced it.

## D43 — A deaf patron gets the caption track, and the resolver says who broke it (§5.3, §5.4)

**A closed-caption track and a subtitle track are not two flavours of the same
thing.** The first carries speaker attribution, sound effects and music cues; the
second carries dialogue and nothing else. D8 has always said so — its language
order is "(3) first ClosedCaption track; (4) first subtitle track" — and the code
collapsed both into "RPL order" in two independent places. On a show carrying
both, with no venue preference configured, whichever track the playlist happened
to list first won. That is a coin flip, and it lands on the wrong side half the
time, and the patron cannot tell: the picker shows two languages and says nothing
about which one omits the sound cues they came for.

Fixed on both sides of the seam, because either alone is decoration:

- `rpl.LanguagesByAccessibility` ranks languages by their best track's
  `AccessibilityRank`, ties broken by playlist order, and `acsp.selectLanguages`
  uses it for D8 steps (3)/(4). The venue's configured preference still outranks
  it — a venue that chose French for its screens made a decision about its
  audience that a track-kind heuristic must not quietly overturn.
- `CaptionLinkState.AvailableLanguages` now reports that priority order rather
  than raw RPL order. This is the half that reaches a phone: `internal/web`'s
  `defaultLanguage` falls back to `available[0]` for a patron with no explicit
  choice and no Accept-Language match, and its comment already claimed to be
  implementing D8 (3)/(4) while receiving playlist order. The comment was false
  and the behaviour was wrong; both are now true.

**§5.3's "classify every unresolved locator form BY SERVER FAMILY" was half
built, and the built half had no reader.** `UnresolvedForms()` counted forms and
was called by exactly one thing: its own test. Meanwhile `Request.ServerFamily`
sat on the wire and `handleAnnounce` took only `ServerID`, so a server that
identified itself was ignored. The result was a tally nobody could see, keyed by
the one field that cannot be acted on: "3 unresolved `scheme:dcp` locators" says
a form exists; "GDC emits `scheme:dcp`" is a handler to write and a vendor to
ask. Coverage is supposed to grow from real observations (B1), and observations
without their source do not compose across venues.

Now: the announced family wins, the auditorium profile's configured value stands
in when the server declares none (the common case under B1), and neither known
means EMPTY rather than "unknown" — a placeholder compares equal across two
appliances talking to two different vendors and merges their evidence into one
invented shared problem. Earlier observations keep the family they were recorded
under; re-attributing them on a family change would fabricate evidence that a
vendor emits a form nobody saw it emit. The tally reaches
`SystemReadiness.UnresolvedLocators` and renders on the §8.2 caption panel, and
the row is ABSENT when nothing was observed — "Unresolved locators: none" would
claim every locator resolved, which an appliance that has fetched nothing cannot
support. §9.4 holds throughout: the form travels, the locator never does, because
a locator can embed a film title.

**The mutation pass found more than the code did.** Three of six mutations
initially passed:

1. `BestKindFor` returning the LAST resource instead of the most accessible one
   broke nothing — every fixture happened to list each language's best track
   last. A fixture that lists it first now exists.
2. Deleting the supervisor's read of the tally broke nothing. Adding a reader is
   not the fix; a reader nothing tests is the same defect one level up.
3. Deleting `ServerFamily: aud.ServerFamily` from `captionMachineOptions` broke
   nothing — the identical shape of the D38 wrong-room defect, where the wizard
   collected a value, the profile stored it, the machine implemented the
   behaviour, and production never passed it across.

**So the class got a structural fix, not a third patch.** The five caption
dependencies were five fields on `supervisor` assigned at two call sites —
`main()` and the test fixture — which is precisely why a field missing from one
could pass the suite. They now travel as one `captionStack` built by one
constructor that both callers use, following the precedent `newCaptionLoader`
already set. A dependency that is not wired is now not wired for anybody, and
the tests notice.

**Left deliberately undone.** `RequestLanguage` still has no production caller.
Production sets no `EagerLanguages` cap, so every language is fetched eagerly and
the on-demand path cannot be reached; wiring a hook that is a no-op in every
shipping configuration would be theatre. Choosing a cap means guessing at a
memory budget without having measured one against real content (B7), and the
fan-out's per-language "loading" state does not exist yet — `kindByLang` presence
currently means "loaded", so a carried-but-unfetched language would render as
"this show has no captions in your language", which is fail-wrong. That is the
work the cap requires, and it is recorded rather than half-done.

## D44 — The application is OpenAccessBridge (project-wide rename)

**What changed.** `CaptionBridge` → `OpenAccessBridge` everywhere: the Go module
path (`github.com/simpledcp/openaccessbridge`), all three binaries
(`openaccessbridge-{core,media,firewall}`), the systemd units, the nftables table
`inet openaccessbridge`, the on-disk paths `/var/lib/openaccessbridge` and
`/run/openaccessbridge`, the `OPENACCESSBRIDGE_*` environment prefix, the update
bundle magic (`CBUPD1` → `OABUPD1`) and its `.cbupd` → `.oabupd` extension, the
patron session cookie (`cb_session` → `oab_session`), and every user-visible
brand string. The GitHub repository is now `simpledcp/openaccessbridge-app`.

**Clean break on runtime identifiers, and no migration code.** Renaming the
nftables table, the state and runtime directories and the bundle magic would
strand an appliance upgrading in place — the old `table inet captionbridge` would
keep enforcing while verification looked for a table that was not there, which is
a security row stating the opposite of the truth (guardrail #4, the D17/D37
defect class). No migration was written because there is nothing to migrate:
BLOCKER B6 means no appliance has ever been deployed to a lab or a venue. If that
ever stops being true, a migration is required BEFORE the first install, not
after.

**Two things deliberately keep the old name, because they are not ours to
rename.** The build host's directories — `/home/libserv-2/captionbridge` (root
owned, no passwordless sudo per D0) and `/home/libserv-2/captionbridge-app` — are
facts about a machine, not brand strings. The first sweep rewrote them anyway,
which turned D0, STATUS.md's post-compaction orientation block and a copy-pasteable
build recipe into instructions naming directories that do not exist. Reverted, and
both records now say WHY the old name is still there.

**The sweep's own failure mode is the lesson.** A global substitution is fast and
uniform, and both properties are the problem: it cannot distinguish a product name
from an external identifier, and it applies its mistake everywhere at once. Three
classes came out of it, none of which a compiler or a test suite can see:

1. *Real-world identifiers rewritten as if they were brand* — the host paths
   above. Caught only by executing the documented commands.
2. *Grammar broken by a vowel* — "a CaptionBridge" is correct and
   "a OpenAccessBridge" is not, in an operator-facing refusal message and two doc
   comments. The Spanish demo caption `"Bienvenido a OpenAccessBridge."` is
   correct as it stands and must NOT be "fixed": there "a" is a preposition.
3. *Layout broken by three characters* — `OpenAccessBridge` is three wider than
   `CaptionBridge`, which pushed a §3.1 box-drawing border out of true, misaligned
   a §3.5 hanging indent, and carried 22 comment lines over the wrap width. Every
   affected line is now back to exactly its pre-rename column.

**One orphaned abbreviation was found and fixed.** The patron session cookie was
`cb_session`, and after the rename "cb" expanded to nothing anywhere in the tree.
It is the product's only cookie; renaming it costs nothing because nothing outside
the constant referenced the literal. `internal/qr`'s test payload `"CB"` was left
alone on purpose — it is an arbitrary two-byte QR payload, and a three-byte one
could change the symbol version the test's geometry asserts.

**Unverifiable, and flagged rather than guessed.** `buildplan.md`'s
`Source: OpenAccessBridge_Project_Concept.md` cites a concept document that lives
outside this repo. It was renamed with everything else; if the actual file is
still named for the old brand, that citation now points at a name that does not
exist.

## D45 — Docker is a second packaging of the same appliance, not a different one

**What was asked.** Deploy the application via Docker in addition to the native
Linux install.

**What was built.** One image (`deploy/docker/Dockerfile`) carrying all four
binaries, run three ways from the same files: the appliance as three containers
(`docker-compose.yml`), a laptop/CI stack (`docker-compose.dev.yml`), and one
container for a first look (`openaccessbridge-demo`). The appliance file mirrors
the systemd units one-to-one — same flags, same accounts, same capability split
— so a reader of either can predict the other.

**Decisions, and why each was taken.**

1. *Three containers, not one, for the appliance.* §3.5's privilege separation
   is a property of the process boundary: only the helper is privileged, and a
   media fault must not take the caption lease with it. Three containers keep
   each of those as a container-level fact (its own capability set, its own
   restart policy, its own health), which one container with an in-process
   supervisor would reduce to a promise. The single-container demo exists for
   the case where none of that is the point.

2. *Host networking, required.* The helper applies nftables and the forwarding
   sysctls to the host's network namespace; media hands phones host ICE
   candidates on the patron NIC, which behind Docker's NAT would be a bridge
   address no phone can reach; core binds the patron NIC on :80 and admin on
   loopback as the unit does. A bridge network would make every posture claim
   about the wrong namespace.

3. *The helper's privileges are the measured minimum, not `privileged: true`.*
   `cap_drop: ALL` + `NET_ADMIN`/`NET_RAW`, with `apparmor=unconfined` and
   `systempaths=unconfined` lifted for that one container. Measured on this
   host: Docker mounts `/proc/sys` read-only, and with that lifted the default
   AppArmor profile (`deny /proc/sys/[^k]** w`) still refuses the write; with
   both lifted the forwarding sysctls are writable and `nft` lists and loads the
   host's tables, under the default seccomp profile, a read-only root and
   `no-new-privileges`. `privileged: true` also works and grants device access
   and every capability; it was not used.

4. *The appliance host's dockerd must run with `bridge: none`, `ip-forward:
   false`, `iptables: false`, `ip6tables: false`.* Measured: in host mode
   `/sys/class/net` shows `docker0`, which §9.3's bridge scan flags as critical;
   dockerd sets `ip_forward=1` at start, which the watchdog would flip back every
   30 s while the dashboard screams; and Docker's own FORWARD/NAT rules do not
   belong beside a forward chain that never accepts. This makes the host unable
   to run bridge-networked containers, which is the correct shape for a
   single-purpose appliance and is documented as such.

5. *Ubuntu 24.04 as the runtime base.* It is the base the audio path was verified
   on (GStreamer 1.24.2, BLOCKERS B4; nftables 1.0.9). The image is ~400 MB, most
   of it `gstreamer1.0-plugins-good`'s dependency chain (pulse/gudev/dbus →
   systemd; libxml2 → ICU), and that package is not optional: it carries
   `level`, `rtpopuspay` and `udpsink`. A leaner base (Alpine's GStreamer is a
   fraction of the size) was considered and rejected for now — it would put the
   encoder on a stack nothing here has measured. Revisit if image size ever
   costs something.

6. *The service account is pinned to uid/gid 1901.* Volume ownership and the
   SO_PEERCRED admission checks (§3.5) have to agree across three containers and
   with whatever the host's account database says, so the number is fixed in the
   image rather than allocated.

7. *Build stamps are mandatory.* The Dockerfile refuses to build without
   `VERSION` and `BUILD_NUMBER`; `make docker-build` supplies them from git,
   exactly as the native build does. The alternative — defaulting the build
   number to 0 — would produce an image whose update surface silently reports
   "cannot judge" (D32), which is the unstamped-binary failure the invariants
   suite exists to catch. Consequence: `docker build .` by hand fails with the
   reason. CI's checkout is now full-depth for the same reason; a shallow clone
   stamped every CI binary as build 1.

8. *Publishing is on version tags only.* CI builds and smoke-tests the image on
   every push and PR, and pushes to GHCR only on a `v*` tag: a release is a
   deliberate act with its own numbering, never a side effect of merging.

**The defect this surfaced in the native deployment, and the contract that
replaces it.** The first three-container run died in the helper with
`chmod /run/openaccessbridge: operation not permitted`. `ipc.ListenWithOptions`
forced the socket directory's mode on every start — media to 0700, the helper to
0750 — and the helper, root but with a capability set of exactly `NET_ADMIN` and
`NET_RAW` (no `CAP_FOWNER`, no `CAP_DAC_OVERRIDE`), cannot chmod a directory it
does not own, nor create a socket in one that is not group-writable. The systemd
units have the same capability set. The native install only worked because
`RuntimeDirectory=` re-owns the directory to each unit's user on every unit
start; even so, `core` could not create the §9.4 debug-capture sink after a
helper restart (the directory was then root's, mode 0750). Under any other
supervisor the helper died on its next restart.

The contract now: the directory is provisioned by the platform as
`openaccessbridge:openaccessbridge` **0770** (`RuntimeDirectoryMode=0770` in all
three units, the tmpfs volume's mount options under Docker, the demo
entrypoint); the helper runs with the shared group as its **primary** group
(`Group=`, `user: root:openaccessbridge`); and a process that finds the
directory already there leaves its mode and ownership alone after checking it is
not a symlink, not world-writable, and owned by itself, root or the shared
group (`ipc.prepareSocketDir`, `checkSharedSocketDir`). A process that creates
the directory applies its own mode as before, so a dev host is unchanged. The
policy is a pure function with its own table of cases, because the real cases
need accounts a test does not have.

**What an adversarial review of the design added (2026-08-27).** Six lenses
attacked the draft and two skeptics tried to refute each finding; twenty-six
survived, most already answered by the working tree, and these changed what was
built:

- *core could not bind :80 on the appliance.* A container runtime hands a
  non-root user no ambient capability set, so `cap_add: [NET_BIND_SERVICE]` is
  lost at exec; Docker's own relaxation (`ip_unprivileged_port_start=0`) applies
  to a bridge namespace, not the host's. Measured: `bind: permission denied` in
  host mode, and serving after the Dockerfile set `cap_net_bind_service=+ep` on
  the binary. And core then exited 0 on that refused bind, which
  `Restart=on-failure` would not restart; it exits 1 now.
- *Docker masks `/proc/asound`* (an empty read-only tmpfs) in every
  unprivileged container, and `capture.ALSAEnumerator` read that as "no cards"
  with no error — the exact confusion its own error branch exists to prevent.
  The enumerator now refuses a tree with no card list, naming the likely cause,
  and the media container gets `systempaths=unconfined` (still the service
  account, no capabilities, read-only root).
- *`devices: /dev/snd` drops `by-id`/`by-path`*, the symlink directories the
  stable §6.1 identity is read from, and freezes the node set at create. The
  host's `/dev/snd` is bind-mounted live instead, with access from a cgroup
  rule for ALSA's character major. Device listing only — B3 stands.
- *`ca-certificates` is needed*: core resolves `https` caption locators with the
  system trust store; `ubuntu:24.04` ships none. Installed, for parity with a
  native host.
- *`docker pull` cannot work on a configured appliance*: the output chain
  drops every new outbound flow but ACSP and a support window's one address.
  Upgrades are `make docker-save` → `docker load` → `up -d`, documented with the
  schema-downgrade caveat; publication to GHCR (tags only) serves build hosts.
- *The dev stack's posture rows lied green.* With the helper on a bridge
  network the SSH row measured the container's empty `/proc/net/tcp` — "SSH
  disabled" while the laptop's sshd listened — and the bridge row saw none. The
  helper is on the host network in the dev file now, so every row describes the
  laptop as a native dev run's does. Its published ports are loopback-only by
  default, since the wizard answers without a credential at first boot.
- *A 1901-owned shared directory lets a compromised core or media replace the
  helper's socket*, and a chmod/chown by path after bind follows a symlink
  dropped in that window. The directory is now provisioned root-owned and
  sticky (1770) under Docker and in the demo; sockets are created at their
  final mode by umask, their group set with `Lchown`, and what is at the path
  verified to be this process's own socket before it is served. Under systemd
  `RuntimeDirectory=` re-owns the directory per unit, so the units stay at
  0770 — see the open item below.
- *The wizard cannot be completed on a stock Docker host*: `docker0` is a
  bridge device, the bridge check is critical in every profile, and setup
  refuses to complete over any critical warning. `deploy/docker/daemon.json`
  now ships with install steps, and the README's first-boot sequence says
  what the ruleset does to the operator's own connection: no new inbound
  connections in any profile once it loads, so the tunnel is opened first and
  kept; both NICs static, since no DHCP is admitted; the profile chosen in the
  wizard takes effect on core's next start.
- Smaller: `make` refuses to stamp from a shallow clone (CI had been stamping
  build 1); native `make build` is now `CGO_ENABLED=0 -trimpath` too, so the
  README's "no cgo" is a setting rather than an observation; the Dockerfile
  asserts every GStreamer element at build time, drops the unused ALSA plugin
  and the base image's spare uid-1000 account, and tightens the stamp guard to
  a positive integer; the smoke test now checks that no container restarted,
  that core itself reports both helpers alive, the directory's provisioned
  identity, and a clean helper restart.

**Verified live on this host (2026-08-27).** `make docker-smoke`: three
containers from the image, helper `root:openaccessbridge` on the host network,
core and media as 1901 on a bridge, on the shared root-owned sticky tmpfs; all
healthy with zero restarts; core's own status reporting both helpers alive
across container boundaries; both sockets with the unit modes; the helper
restarted into the shared directory and seen alive again; `/healthz`,
`/accessibility`, the setup wizard, caption languages and
`playback_available:true` with two real `gst-launch` Opus encoders; no
ERROR-level line. The single-container demo: the same, and a clean `docker
stop` in 0.25 s with core logging its shutdown phase. On the host network as the
service account with the file capability: core serving on `:80`. `make check`
green. The helper's sysctl write and `nft` read under the appliance container's
exact option set, measured by writing the host's current value back.

**Open, and recorded rather than half-built.**

- *core does not verify the helper's identity at Dial.* `SO_PEERCRED` on the
  client side would tell core the listener's uid; today an impostor socket at
  the helper's path would be believed. The sticky directory closes the
  replacement route under Docker; the code-level check belongs with a
  dashboard row that says whether the helper is privileged (the D17 stance:
  measured, not assumed), and that is a feature, not packaging.
- *The systemd units keep 0770 with per-unit ownership.* The sticky posture
  needs only the helper's unit to own `RuntimeDirectory=` and the other two to
  take `ReadWritePaths=` on it instead; that restructuring was not made on a
  host where systemd cannot be exercised.

**Not verified, and why.** The appliance stack itself — host network, the helper
with `--allow-apply` — was not brought up here: it would apply a default-deny
ruleset and `ip_forward=0` to this development machine, which is not an
appliance (B5, D0). The `/dev/snd` bind was exercised only as far as listing
this host's cards (B3). Podman was not tried. Nothing about phones, venues or
cinema servers changed (B1–B8).

## D46 — The appliance posture, executed: a network namespace stands in for the appliance

**What was unproven.** Everything §9.1 and §9.3 promise about the network — a
default-deny ruleset actually loaded, IPv4 and IPv6 forwarding actually zero,
the posture MEASURED back off the kernel rather than asserted, §3.3's watchdog
actually restoring a flipped knob, and §8.1's wizard actually completing over a
green posture — had never been executed anywhere. B5 says why: applying the
ruleset needs root on a machine that can afford to lose its network, and this
development host is not one (D0). Every test to date asserted the GENERATED
rules; nothing had ever handed them to a kernel.

**Why not a VM.** The obvious answer was a two-NIC guest. This host cannot run
one: the CPU is an i7-5820K, which has VT-x, but the flag is absent from
`/proc/cpuinfo` and `kvm-ok` reports no KVM extensions — it is disabled in
firmware, and enabling it needs a reboot and console access on a box with six
weeks of uptime and other people's sessions on it. Emulation without KVM was
rejected as slow and, worse, a different kernel path than the one that matters.

**What was built instead** (`deploy/docker/netns-appliance-test.sh`, `make
docker-posture`). The three processes run in three containers that share ONE
network namespace — exactly as they share the host's on an appliance — and that
namespace has two interfaces of its own, one per Docker network standing in for
the theater and patron zones. The helper gets the capability set the shipped
compose file gives it and `--allow-apply`. What it then does is not simulated:
`nft -f` loads a real table into a real kernel, `applySysctls` writes real
`/proc/sys/net` knobs, and `verify.Run` reads back the same kernel. A namespace
is not an appliance, but it is the same kernel, and every mechanism under test
is per-namespace.

**Measured, on the first full run (2026-09-02).**

- The ruleset loads: `table inet openaccessbridge` with `policy drop` on input
  and output, an **empty** forward chain, patron web admitted only as
  `iif "eth1" tcp dport { 80, 443 }`, WebRTC only as `udp dport 10000-20000`,
  and ACSP egress only as `oif "eth0" ip daddr <server> tcp dport 4170`. The
  interface assignment made in the wizard reached the kernel rules intact.
- All five forwarding knobs read 0 — v4 and v6, `all` and `default`.
- The appliance's own report says `firewall_active:true` **and**
  `firewall_introspected:true`: proven by reading the kernel, which is the
  distinction D17 exists to preserve. `firewall_profile_version` is
  `booth_diagnostic@b33c1937`, which core leaves empty unless the helper
  answered `applied:true` — the decisive evidence that a kernel accepted it.
- The zones are separated BY BEHAVIOUR, not by configuration: the patron page
  answers on the patron network and the same port is dropped on the theater
  network.
- §8.1's gate held in both directions: completion was refused while the posture
  was red (`forwarding_enabled, firewall_inactive, default_password_set`) and
  succeeded once it was green, latching setup mode closed.
- §3.3's watchdog put a deliberately flipped `ip_forward` back in 8 seconds and
  said so — `forwarding_enabled_detected`, `source:runtime_watchdog`,
  `reasserted:"sysctls"`. Both halves of the sentence, not just the repair.
- This host was untouched throughout: same namespace, `ip_forward` still 1, no
  `openaccessbridge` table anywhere outside the test namespace.

**The safety property is the ordering, and a review is what found it.** The
helper's watchdog calls `applySysctls()` unconditionally 30 seconds after it
starts — no core, no wizard, no apply request needed, because on a fresh boot
the posture reads flipped. So a helper started in the wrong namespace would
zero this machine's forwarding knobs half a minute later, whatever the script
checked afterwards. The container is therefore CREATED, its configuration
gated (network mode not `host`/`none`/`container:`, attached to exactly the two
test networks, no shared host PID/UTS/IPC namespace, not privileged), and only
then STARTED. The earlier draft checked the namespace from inside the running
container, which is confirmation after the fact. Every gate is an abort, never
a warning.

**Interface names are not stable, and that was measured rather than assumed.**
Docker's `ethN` assignment for a container on two networks is
non-deterministic: three identical runs on this host produced theater=eth0,
then theater=eth1, then theater=eth0, and a GitHub runner produced the
opposite of the first. A test that assumed positional ordering would fail
roughly half the time, at random, and the failure would look like a firewall
defect — the ruleset would admit patron traffic on the theater side. So every
interface in the harness is resolved by the MAC Docker assigned to each
network, matched against `/sys/class/net`, and never by position. The same
reasoning applies to the one route fact the scope check needs: what §9.3
requires is that the THEATER interface carry no default route, so that is what
is asserted — not the stronger, environment-dependent claim about which
interface does carry it. (On the appliance itself this is moot: the interfaces
are real NICs named by the installer in the wizard.)

**One warning remains, and it is named rather than tolerated:**
`dns_internet_leak_across_interfaces`, because the namespace's resolver is
Docker's own on 127.0.0.11, which belongs to neither zone's plan. It is a
property of the sandbox, it is a warning rather than a critical outside the
production profiles, and it does not block setup. The test asserts that it is
the ONLY remaining warning, so a second one appearing is a failure.

**Two assertions the review round added after the fact, both about not
believing a green answer too easily.** §9.3 reporting "no bridge device
present" is only worth something if `/sys` is namespace-scoped — a leaked host
sysfs would show `docker0` and the scan would say the opposite — so the test
now asserts, in both processes that run the pass, that the visible netdevs are
exactly this namespace's (built from the MAC-resolved names, not from a
positional guess) and that none has a `bridge/` subdirectory, which is
byte-for-byte what `scanBridges` reads. And the containment check is now
labelled for what it is: it reads a FRESH container namespace, which would
never hold the host's tables anyway, so it proves the table did not follow the
image — not that the host's ruleset is clean. Reading the host's own tables
needs root, which this script deliberately does not take; the strong evidence
that the host was untouched is the namespace identity, the forwarding knob that
never moved while the appliance zeroed its own, and the host's interface list.

**What is still not proven.** The appliance runs all three on the HOST's
network with `deploy/docker/daemon.json` in force; that arrangement, the
systemd units, and real NICs remain unexercised, as does every hardware blocker
in BLOCKERS.md. What changed is the size of the gap: it is now "the host
namespace and real hardware", not "the entire network posture".

## D47 — Live transcription of the HI feed is a labelled, voluntary fallback, never captions (ACCEPTED IN PART)

> **ACCEPTED IN PART, 2026-12-11.** The product owner accepted this record's
> proposal (gate item 1 below) and its defaults for OPEN items (a), (b), (c), (d)
> and (f) as written. The same day the owner adopted `freeze-append` as the
> punctuation freeze policy for the Phase 1 N100 run ("adopt freeze append"),
> accepting its reduced punctuation for Phase 1 (budget section). Two
> sign-offs were left outstanding, and Phase 1 does not start until both are
> written down: the accuracy pass threshold (gate item 2,
> OPEN item (e)) and the brief owner's acceptance of the guardrail #1 reading
> (gate item 3). On 2026-12-14 the owner set the threshold,
> **95% word accuracy (WER ≤ 5%)** ("95% pass mark approved"), from the
> proposal in `docs/research/asr-accuracy-threshold.md`, and then the rest of
> that rule as the proposal recommends (item (e)); what remains of (e) is
> engineering detail fixed with the corpus before the thread sweep. **The
> guardrail #1 sign-off was given on 2026-12-17.** The owner also offered a GTX 1080 for the dev host; B9 records
> what it is for (reference tooling) and what it is not (evidence for any go
> criterion — the appliance is a CPU-only N100).
>
> Nothing in this record is built, and nothing in the appliance has changed
> because of it: no Go code, no unit, no profile flag, no patron string. It is
> the Phase 0 output of the live-transcription research,
> `docs/research/live-transcription.md` ("the report" below). Where this record
> and the report differ, this record is newer; the report carries an errata
> block listing each difference, and each one is also flagged *(departs from
> the report)* where it appears below.
>
> **Evidence labels** are the report's (its "Evidence labels" table): [M]
> measured, [P] published by a vendor, paper or standard, [R] a fact about this
> repo with a file and line, [E] an estimate that says whose and from what, [U]
> could not be verified. Every [M] here is on the dev host (an i7-5820K, CPU
> only) unless it says otherwise; none is on target hardware.
>
> **The dev-host harness baseline (2026-12-11).** After the report was written,
> the Phase 1 harness in `spikes/asr/` was run on the dev host, reviewed, fixed
> and run again: `spikes/asr/BASELINE.md`, 111 runs (the first, 97-run baseline
> is superseded), compute included, real-time paced, three
> clean speech clips and four synthetic non-speech clips, **every word timing a
> machine draft that no person has checked**. Its figures are cited below as
> [M, dev host, unverified refs]. They show how the candidates behave relative to
> each other on one machine. They are **not** evidence for or against this
> record's budget or any go criterion — except where a figure depends on
> neither the hardware nor the reference, such as words written on synthetic
> non-speech, which is stated as a dev-host result — and they changed several
> statements this record made before it existed — chiefly that the primary candidate's
> punctuation model rewrites text already on screen (budget section).

**The Phase 0 gate — what sign-off means.** Three things, each written down by
the person who owns it:

1. The product owner accepts automatic transcription of the HI feed as a
   **labelled, voluntary fallback for films with no authored caption track** —
   one that never replaces authored captions, is never presented as them, and
   is never advertised as captioning. **Signed 2026-12-11.**
2. The product owner sets the Phase 1 accuracy pass threshold (OPEN item (e)
   below) **before** any Phase 1 run. A threshold chosen after seeing the results
   is not a gate. **Set 2026-12-14: 95% word accuracy (WER ≤ 5%), with the
   rule around it** (item (e)); the engineering detail is fixed with the
   corpus before the thread sweep.
3. The owner of the brief accepts the guardrail #1 reading below. If that is the
   same person as the product owner, one signature covers both; they stay two
   lines because they are two questions. **Signed 2026-12-17: the narrow reading,
   as a fallback for films that have no CCAP track.**

**Owner's decisions of 2026-12-17, which change what follows.** After watching
both engines on a film through the live HI feed (`spikes/asr/README.md`, "Live
test"), the owner dropped Zipformer ("I would not even offer it as an option").
**Nemotron EN replaces it as the Phase 1 primary**; wherever this record still
says "primary" of Zipformer, or plans a fallback to it, that is superseded. There
is no chosen target hardware yet, so quality comes first and testing continues on
the dev host. The N100 figures and gates below stay as written until hardware is
chosen; nothing measured on the dev host meets them.

Signing also accepts the defaults for OPEN items (a), (b), (c), (d) and (f)
below, unless the owner writes a different choice next to the item. Item (e)
has no default to accept: it must be written. The engine-child contract and the
IPC shapes further down are **provisional design notes**, not decisions; Phase 2
records them in its own decision once Phase 1 has chosen an engine, and signing
D47 does not lock them in.

**What was asked.** Can the appliance give patrons text for films that have NO
caption track by transcribing the HI feed live — latency first, D-Cinema
conventions kept as closely as possible? What this record proposes: yes, as a
separately named, separately budgeted, off-by-default fallback, with the engine
chosen only after Phase 1 measures the candidates on target hardware. **Nothing
measured so far supports choosing an engine**, and nothing measured approaches
the accuracy live broadcast captioning is held to.

**Guardrail #1, and the reading this record proposes.** `buildplan.md:31`:
"Captions come from the server-side ST 430-10/ST 430-11 path, never from the
auditorium IR/RF emitter. Reverse-engineering Dolby/USL/QSC/Sony receiver
protocols is explicitly out of scope as the initial path and is not assumed
anywhere in this plan." Guardrails 1–6 are "lifted directly from the brief and
treated as invariants throughout" (`buildplan.md:29`), so no decision record can
narrow one on its own.

- *Strict reading:* every piece of text a patron reads during a film must come
  from ST 430-10/-11. Under it ASR is forbidden, and this record stops at
  Phase 0.
- *Narrow reading:* the guardrail fixes where CAPTIONS come from, and what it
  forbids is the emitter and receiver-protocol reverse engineering.
- **Accepted by the brief owner 2026-12-17: the narrow reading, and only
  on three conditions that keep it honest.** (1) The output is not captions in
  name, in code or on the wire: grade "Automatic transcript", a track kind whose
  `IsCaption()` is false, and it never makes `CaptionReady()` true
  (`internal/model/captionlink.go:117-124`). (2) Its source is the processor's
  HI output, read through the appliance's own audio input — not the emitter's
  RF/IR signal, not any receiver protocol. (3) The authored ST 430-10/-11 path
  always wins when it has a track (activation, below). If the brief owner
  prefers the strict reading, the feature does not proceed and nothing else
  here matters.
- **What this reading rests on, said plainly.** It works mainly by declaring the
  output not-captions, so that a guardrail about where captions come from does
  not reach it. Condition (2) is a difference of tap point, not of source: the
  HI output being tapped is usually the same signal that feeds the IR/RF
  emitter [E]. Guardrail #3 (`buildplan.md:33`) makes consumer analog input a
  supported audio path; it says nothing about that input as a source of text,
  and is not cited as support. The brief owner should sign knowing this.
- Guardrails #5 (no persistence) and #7 (no silent degradation) apply to the
  transcript in full. Nothing in this record relaxes either.

**The ASR latency budget is separate from D9, and so is its metric.** D9's
400 ms target / 500 ms warning (`DECISIONS.md:84`) stays the budget for authored
captions. No offline ASR measured meets it at p90, even on the dev host and
even before the hop to the phone (lowest engine-output p90 in the harness
baseline: 0.61 s, Nemotron 3.5 at 160 ms [M, dev host, unverified refs]), so
ASR gets its own:

- **Metric — word lag:** from the END of a spoken word at the HI input, per a
  human-verified word-timing reference, to that word being visible on the
  patron's phone, with audio fed at real-time pace so compute, queueing and
  fan-out are all included. This is **stricter than** FCC 47 CFR
  79.1(k)(2)(vi), which stops at the program origination point; it is more
  favourable than 79.1(j)(2)(ii), which wants text when speech BEGINS, by about
  one word's duration. That choice is deliberate (a word cannot be recognised
  before it is spoken) and is stated so nobody mistakes it for the FCC's measure.
- **Budget (proposed): word lag p50 ≤ 1.5 s, p95 ≤ 2.5 s**, on target hardware,
  under media load, with punctuation and casing INCLUDED in the measured
  configuration. An ALL-CAPS unpunctuated stream does not count as meeting it:
  FCC 79.1(j)(2)(i) asks for "appropriate punctuation and capitalization", and
  the Zipformer candidate produces neither without a second model.
- **A greedy transducer alone only appends; with the punctuation model it does
  not** *(departs from the report, §3.5)*. The transducers' own words were never
  revised in any run [M, dev host, `greedy_search`; and 0 word revisions in
  every harness-baseline row], so for a bare transducer a word is final once
  the next word starts. But the budget requires punctuation and casing, and the
  Zipformer gets them only from a separate online punctuation model, which
  **rewrites text already on screen**: 34 casing or punctuation changes to shown
  words across the three clips, and 369 in a 10-minute continuous run, with one
  word re-cased or re-punctuated 18.5 s after it was spoken [M, dev host,
  unverified refs; `--punct-mode every`, which re-punctuates the whole open
  segment on every update]. So:
  - **Criterion 1 is judged on display-stable lag for any configuration that
    rewrites shown text**: the clock stops when the word, with its casing and
    punctuation, stops changing. For Zipformer+punct that figure is 0.63–0.64 s p50 /
    1.59–1.68 s p95 on clips, but **3.14 s p95 in continuous running** (3.27 s
    with the 20 s forced reset off) — over the proposed 2.5 s [M, dev host,
    unverified refs]. Its word-only lag (0.82–0.84 s p95) is not the criterion-1
    figure.
  - **A punctuation commit (freeze) policy is required before Phase 1** can
    judge Zipformer+punct: for example, punctuate only words at least N words
    behind the tail and never touch them again. Phase 1 measures it with the
    policy on. `--punct-mode endpoint` is not that policy: it shows no
    punctuation until the segment ends, then rewrites the segment at once.

    **Adopted 2026-12-11: `freeze-append`, for the Phase 1 N100 run.** Three
    policy families were measured on the dev host under a decision rule fixed
    before the real-time runs (`spikes/asr/BASELINE.md`, "Punctuation freeze
    policy (2026-12-11)"). Every freeze policy brought continuous
    display-stable p95 from 3.14 s to 1.17–1.43 s, and the maximum from 18.5 s
    to 2.15 s. `freeze-append` rewrote nothing shown and keeps
    `revises:false`: a word is shown once the next one starts, its mark is
    decided M words later, and nothing shown is changed. [M, dev host,
    unverified refs.]

    The rule's outcome turned on its tie clause ("differences under 0.05 F1
    count as ties"). Read strictly, no policy passed: `freeze-append` failed
    on fidelity to the same model run with full context (CAP 0.844 against a
    bar of 0.88 for M=1 L=8; for M=0, CAP and, at L=8, STOP against that
    model), and for M=0 also on COMMA against the reference (0.266 against
    0.306), although against the reference its STOP and CAP were at the
    full-context model's own level.
    Read as ties, the rule selected `freeze-append` M=1 L=8 H=0.8 s, whose
    continuous run was made after the rule had been applied.

    **The owner's decision (2026-12-11, "adopt freeze append")** settles that
    question for Phase 1 by accepting `freeze-append`'s reduced punctuation:
    - **Primary:** `freeze-append` M=1 L=8 H=0.8 s (harness preset
      `zipformer-en-int8+punct-phase1`).
    - **Fallback, faster:** `freeze-append` M=0 L=8 H=0.8 s
      (`zipformer-en-int8+punct-phase1-fast`).
    - **Both with `SEGCAP=1`:** a segment's first word is capitalised after a
      silence endpoint (presentation section). `CAPSLC` stays off, because it
      lower-cases real acronyms.
    - **Punctuation quality is re-judged in Phase 1**, on the licensed corpus
      with human-verified punctuation and casing, and reported against the
      full-context (`every`) ceiling of the same audio.

    A confirmation run of both presets, made after the decision [M, dev host,
    unverified refs; continuous 9.6 min; `spikes/asr/BASELINE.md`, "Owner
    decision and confirmation run"]:
    - **Primary:** display-stable 0.84 / 1.43 s p50 / p95, max 2.13 s; Δ95
      0.625 s against the rule's 0.70 s; 0 rewrites. STOP / COMMA / CAP
      against the reference 0.566 / 0.326 / 0.713, where the full-context
      model itself reaches 0.50 / 0.408 / 0.674; CAP against the full-context
      model 0.844. It passes every gate under the tie reading, and strictly
      fails only that CAP leg.
    - **Fallback:** 0.83 / 1.25 s, max 2.15 s; Δ95 0.453 s; 0 rewrites;
      0.529 / 0.266 / 0.712 against the reference. It fails STOP and CAP
      against the full-context model under either reading, and COMMA against
      the reference read strictly (0.266 against 0.306).
    - **`SEGCAP` changed only those capitals.** CAP against the reference rose
      from 0.665 to 0.713 (primary) and from 0.663 to 0.712 (fallback); lag and
      every mark were unchanged. It also adds 14 wrong capitals, where the
      reference continues a sentence after a pause.

    This quality gate depends on the transducer's raw text, not on host speed:
    the raw streams were identical across all seven continuous freeze runs.
    The latency margin is different: on the N100 the primary's Δ95 may be
    0.64–0.69 s [E, unmeasured], so it is measured first there, with the
    fallback beside it. The quality evidence is machine-drafted punctuation,
    18 sentence ends and 19 commas repeated about five times, and the quality
    figures are a proxy.
  - As first measured (`--punct-mode every`), the configuration must declare
    `revises:true` in the engine contract below, or the contract's check must
    cover display text (casing and punctuation), not only words. The adopted
    `freeze-append` declares `revises:false`, and the harness's exact prefix
    check found no update that broke it in any run.
  - Nemotron EN made 0 display revisions; its display-stable p95 (1.33–1.54 s
    against 1.01–1.23 s word lag, 1–4 threads) is a comma or full stop attaching to the
    newest word one update later, not a rewrite [M, dev host, unverified refs].
  - An engine that revises words (Whisper with overlapping windows, Moonshine)
    likewise reports lag at the point a word stops changing, against the same
    budget. sherpa-onnx hotwords need modified beam search, which loses the
    append-only property; hotwords are out of v1 for that reason.
- ASR lag **never feeds `Controller.OverBudget`**
  (`internal/caption/controller.go:345`); it raises its own
  `asr_lag_over_budget`. The appliance cannot measure word lag in service — it
  has no reference for where a word ended — so the in-product `lag_ms` is an
  estimate from tap arrival to emission, labelled as such, and never reported
  as word lag.

**The current estimate, labelled for what it is.** Streaming transducer on an
N100: **~1.0–1.1 s p50 / ~1.8–1.9 s p90 — UNMEASURED on N100** [E]. Best Whisper
(tiny.en, 2 s chunks, Silero VAD): ~1.9 s p50 / ~2.85 s p90 [E] — about
1.5–1.8× worse, and its p90 is already above the proposed p95 budget. Both rest
on contended dev-host data (an i7-5820K with a 1-minute load of 4–12 from other
work; 4 threads ran slower than 2) and on a word-timing reference nobody has
validated: against a second reference the same transducer runs give less than
half the lag (0.44–0.48 s p50 instead of 0.98–1.08 s). These estimates are kept
as the planning figures, labelled [E]; Phase 1 replaces all of it.

What the harness baseline adds, [M, dev host, unverified refs], compute
included, lag to engine output (the hop to the phone is not in it):

| Engine | Threads | Word lag p50 / p95 | Display-stable p95 |
|---|---|---|---|
| Zipformer+punct | 1–4 | 0.59–0.60 / 0.83–0.84 s | 1.59–1.60 s clips; **3.14 s continuous** (2 threads, `every`; 1.25–1.43 s with the adopted `freeze-append`, budget section) |
| Nemotron EN 560 | 1 | 0.74 / 1.23 s | 1.54 s |
| Nemotron EN 560 | 2–4 | 0.53–0.60 / 1.01–1.08 s | 1.33–1.40 s |
| Nemotron 3.5 160 | 2–4 | 0.37–0.41 / 0.69–0.73 s | 0.85–0.89 s (not eligible: punctuation partial) |
| Nemotron 3.5 560 | 2–4 | 0.61–0.66 / 1.02–1.07 s | 1.28–1.31 s (not eligible: punctuation partial) |
| whisper tiny.en + Silero VAD, 2 s chunks | 2 / 4 | 1.60 / 2.63 s; 1.21 / 2.23 s | same |
| whisper base.en + Silero VAD, 2 s chunks | 4 | 1.72 / 2.73 s | same |

- **Why these sit near the low end, not near ~1.0–1.1 s.** The baseline's
  references are machine drafts by Parakeet, the same family as the "second
  reference" above that gave 0.44–0.48 s compute-excluded; adding compute gives
  the harness's 0.55–0.60 s for the Zipformer, so the two agree. That agreement
  is not a validation — both are machine references — and the planning estimate
  deliberately takes the conservative (whisper-alignment) end and adds an
  unknown N100 and the fan-out hop. Which end is right is what Phase 1's
  human-verified timings settle.
- **The Whisper ratio, measured:** about 2.0× the transducers at p50 at
  4 threads (tiny.en 1.21 s against ~0.59 s) and about 2.7× at 2 threads, and
  2.7–3.2× at p95 (2.23–2.63 s against ~0.83 s) [M, dev host, unverified refs],
  against the planning estimate of ~1.5–1.8× [E]. Both are kept; the ranking is
  the same.
- Lag is pooled over the words an engine matched to the reference; words it got
  wrong or dropped have no lag, which flatters engines with more errors
  (whisper tiny.en matched 217 of 248 words, base.en 226, the Zipformer 233).

**Naming and labelling.** OPEN item (a); the default is safe, and it is what
this record uses throughout.

- **Patron-facing grade: "Automatic transcript."** Never "captions", "closed
  captions" or "subtitles". "Captions" means caption-grade content in this repo
  (`buildplan.md:317-320`, D40), and 28 CFR 36.303(g)(1)(v) defines closed movie
  captioning as dialogue AND non-speech information. ASR output has no speaker
  identification and no sound or music cues.
- **The hint says what is missing**, per D40's rule. Proposed: "Computer-generated
  from the film's audio. Will contain errors, and runs a second or more behind
  the speech. Speakers, music and sound effects are not shown. Songs and
  non-English speech may be missing or wrong. [...] means some audio was
  skipped." It is shown before the patron opts in, and as a non-dismissible
  badge for as long as transcript text is on screen. "Will", not "may": dev-host
  WER was 7–15% on clean read speech and 12% in continuous running [M, dev host,
  unverified refs], and film dialogue over music has not been measured. The
  final wording is **open** and is settled by the Phase 4 usability session.
- **Losses disclosed, not fixed, in v1:** sung lyrics (singing is not
  dialogue: the gate may hold it back, or the engine may garble it; Phase 1
  reports which), foreign-language dialogue (every
  candidate is English-only and will render it as confident English nonsense;
  DCMP 604's `[speaking <Language>]` needs language identification nobody has, so
  that rule is dropped), speaker attribution (a line spoken before a cut appears
  after it; roll-up merges speakers; a silence endpoint gives a plain line
  break, never `>>`), overlapping speakers, and character names. ASR is below the
  plan's own "accessibility-critical caption rendering subset"
  (`buildplan.md:1036`), and the label says so by saying what is missing.
- Internal identifiers match the name: `TrackLiveTranscript`,
  `live_transcription_active`, `TranscriptionReady`.
- **Today's page would mislabel it.** `renderGrade` in the working-tree
  `internal/web/assets/patron.js` says "Subtitles — this show has no
  closed-caption track…" whenever `caption_grade` is false. An explicit
  transcript branch keyed on a new `source` field must come before that check.
  That is Phase 4 work, rebased on whatever the patron page is then; the
  uncommitted patron edits in the tree today are not touched by this record.

**Presentation (proposed; built in Phase 4).**

- **Three-row roll-up, base row at the bottom, justified by latency:** pop-on
  would hold each phrase until it is complete, adding roughly a phrase length
  (~2–4 s [E]). It is not justified by FCC receiver rules — 47 CFR 79.101 is a
  TV decoder standard, none of Part 79 binds a cinema, and FCC practice treats
  real-time captioning of prerecorded programming as second-best
  (79.1(k)(2)(xvi)). Live transcription of a film is a stopgap, and is described
  as one.
- **D-Cinema, worded exactly:** the formatter **keeps the D-Cinema device
  limits** — 3 lines, 30 characters per line (ISDCF Doc 9), ISO 8859-1,
  bottom-aligned — while **the presentation model departs from D-Cinema**:
  roll-up, not pre-timed pop-on. Nothing is emitted as ST 428-10. Characters
  outside Latin-1 are mapped (curly quotes to straight, dashes to `-`/`--`,
  ellipsis to `...`), and anything unmappable is dropped and counted. The
  D-Cinema set also allows ♪; v1 never emits it, because it has no music or
  sound tags, so an engine's ♪ (Whisper emits them) is dropped and counted
  like any other unwanted character.
- **Line layout happens on the client.** The server sends words, segment
  boundaries and each boundary's end reason (`silence`, `forced`, `eof`); the
  client lays out lines for its actual width, with 30
  characters as the target at the default size. Today's page caps `.caption`
  at `max-width: 22ch` (`internal/web/assets/patron.css:53`, working tree), so
  the 30-character target needs a CSS change in Phase 4. Server-composed rows would re-wrap at
  large A+ sizes inside an `overflow: hidden` stage and silently lose the top of
  the window — for exactly the low-vision deaf patrons who use A+
  (`buildplan.md:505`).
- **A new line only after a silence endpoint** (2026-12-11, with the freeze
  policy's adoption). A forced end (rule 3's 20 s limit, which often falls
  mid-sentence and sometimes mid-word) and the end of input continue the
  row; the engine contract and the hub carry the end reason so the client
  can tell them apart. The first word after a silence endpoint is capitalised
  (`SEGCAP`, budget section); no full stop is added at a segment boundary.
- **Screen readers get a separate, off-screen, append-only live region** that
  announces only newly shown words; the visual window is `aria-hidden`. The
  current stage is `aria-live="polite" aria-atomic="true"`, which would re-read
  the whole window on every update.
- **States (guardrail #7, D40):**

  | State | Patron sees | Staff sees |
  |---|---|---|
  | Engine running, nothing transcribed for a while | "Nothing transcribed right now" (never a blank box: D40) | — |
  | Low confidence / high noise | "Hard to hear — text may be unreliable" | `asr_low_confidence` |
  | Running behind (estimate above a threshold, ~6 s [E]) | "Running behind" | `asr_lag_over_budget` |
  | Skip to live | `[...]` in the text | `skipped_audio_ms` count |
  | Engine died | the existing unavailable state | `asr_engine_failed` (critical only while ASR is the active source) |
  | Authored captions failed, transcript substituting | "Closed captions are unavailable right now. An automatic transcript is shown instead." | the authored-caption failure, **still critical** |

  The idle copy describes only the system *(departs from the report, which had
  "Listening — no speech right now")*: the gate can hold back speech it fails
  to detect *(corrected 2026-12-13: an earlier draft said "the music gate
  removes speech under music", which describes the gate this record rules out —
  see "The gate holds back words only when nobody is speaking")*, and speech
  the model fails to decode produces no text, so the
  appliance cannot know that nobody is talking and must never tell a deaf
  patron so.

  The low-confidence state is the only runtime signal of transcription quality.
  Without it, garbled text during loud music would sit under the same badge as
  good text, which guardrail #7 forbids. **Nothing yet shows that any candidate
  can drive it.** It would come from the engine's per-token confidence (sherpa
  exposes token probabilities) and the input qualifier's noise-floor estimate
  (`internal/audio/qualifier/qualifier.go:9,47` — the qualifier has no SNR)
  [E]; the harness emits and scores no confidence today. Phase 1 therefore
  measures whether per-segment confidence separates bad text from good on the
  corpus. If it does not for the chosen engine, this state cannot be built as
  specified, guardrail #7 is not met for ASR, and the transcript is not shown
  to patrons until another quality signal exists. That is a condition on
  patron exposure, separate from the six engine go criteria.
- Verbatim, mixed case, punctuated; no italics; no speaker or sound tags in v1.
  Fast dialogue scrolls three rows away in 2–3 s, so a patron "show more lines"
  option or a short in-memory scrollback (memory only, purged at show end) is in
  Phase 4.

**Activation: a `caption.SourceArbiter` in core, and the DCP always wins.**
Evaluated on every caption-link state emission
(`internal/caption/acsp/machine.go:982-986`).

- **Eligible only when all of these hold:** the profile allows it and an
  operator has enabled it; the engine is `ready`; the HI input is present and
  its qualifier state is acceptable (`InputPresent`, `Quality`,
  `internal/model/readiness.go:203-211`); the input is not synthetic
  (`model.SyntheticDevice`, `readiness.go:241` — Whisper wrote text on test
  tones [M]); and the language is one the loaded model supports (in v1, English
  only: a non-English venue default makes ASR ineligible, with that reason
  shown). Eligibility is **not** "HI stream `streaming`": that state comes from
  counted RTP packets (D26) and would tie the transcript to HI audio being
  served to patrons.
- **…and one of three paths:**
  1. ACSP is playing and the language is absent from the **composition-level**
     RPL track set — not per reel, because an uncaptioned reel inside a captioned
     film is usually credits or music [E], and D40's "No captions for this part
     of the program" already covers it.
  2. `OutputMode == disabled`, only under a policy flag that **defaults OFF**,
     because trailers and ads arrive this way too.
  3. No ACSP link at all: staff start it manually, with a D30-style
     acknowledgement, and it ends at `ShowEnded`. With no link the appliance
     cannot see the composition, so it **cannot detect** the real risk here — a
     film that has an authored track, shown with no link. The safeguard is the
     staff acknowledgement, which must say in words that this film has no
     caption track and that the transcript is not captions.
- **The DCP takes over at once.** A per-language owner is added to the hub
  (`SetOwner(lang, source)` and a `PublishCueFrom` that refuses non-owners);
  today `PublishCue` sets a language's kind from whatever cue arrives
  (`internal/caption/fanout/hub.go:181-187`), so a late ASR update could relabel
  a DCP-served language. The arbiter calls `SetOwner(L, "dcp")` before the
  controller publishes, then `asr.stop`. ASR becomes eligible again only on a
  composition change or Terminate Lease (`machine.go:678-689`).
- ASR bypasses `Controller.LoadReel` (`internal/caption/controller.go:56`).

**When an authored track FAILS, the failure stays the headline.** Paths 2 and 3,
and a playlist that will not load (D40 `caption_rpl_unavailable`), can all put
ASR on a film that DOES have authored captions *(departs from the report, §11,
which named path 3 and the playlist only; path 2 is added)*. Then the venue's 28 CFR
36.303(g)(2) duty is not being met, and ASR does not meet it. So:

- the authored-caption failure **stays a critical warning** for as long as ASR
  runs, and ASR running never clears, downgrades or hides it;
- the patron copy says authored captions are unavailable and the transcript is
  a **temporary substitute** (states table above);
- ASR showings are **never listed or advertised as "captioning"**, including in
  the 36.303(g)(8) notices. For a film with no caption track, ASR is voluntary
  under (g)(2) and is not compliance; for a film with one, it is not compliance
  either.
- The effective-communication analysis (36.303(b)/(c)) belongs to the Phase 9
  legal review and has not been done. CRTC 2026-98 and Ofcom's primary
  guidelines were not read (bot-challenge pages); "no regulation requires ASR
  labelling" is **not established**. The labelling here rests on §5.4, D40 and
  guardrail #7. That is enough for this repo's own rules; whether any
  regulation requires more is not established.

**Engine choice is deferred to Phase 1.** The shortlist, with licence status as
of 2026-12-11:

| Role | Candidate | Licence | Status |
|---|---|---|---|
| Primary | sherpa-onnx streaming Zipformer-en 2023-06-26 int8 + online punctuation/casing model | Apache-2.0 per the model cards; **not reviewed** | Not cleared until reviewed: the punctuation model's licence comes only from its Hugging Face card, its training data was not reviewed, and neither archive has a publisher hash. Trained on LibriSpeech read speech only — its real accuracy risk. Phase 1 runs it with the adopted `freeze-append` punctuation freeze policy: preset `zipformer-en-int8+punct-phase1`, fallback `zipformer-en-int8+punct-phase1-fast` (budget section). |
| Primary | Nemotron Speech Streaming EN 0.6B, 560 ms, int8 | NVIDIA Open Model License (2025-10-24) | Needs review: Notice file required; rights **terminate automatically** if a safety guardrail is bypassed; litigation termination, indemnity, export control. Likely N305-only [E] (OPEN item (c)). |
| Licence fallback | Nemotron 3.5 ASR Streaming 0.6B, **560 ms export** | OpenMDW-1.1 | Permissive. The 160 ms export **fails criterion 2 on the dev host** — 2.22 core-s per audio-second (RTF 0.86) at 2 threads, 3.19 (RTF 0.59) at 4 [M, dev host] — so Phase 1 adds the 560 ms export as the likely fallback (1.00 core-s/s, RTF 0.41, at 2 threads; 8.1% WER on the clean clips [M, dev host, unverified refs]), and still runs the 160 ms export on the N100, because CPU scaling to the N100 is unknown in both directions (What is not proven). Punctuation and casing came back **partial** on some clips for both exports; since the budget requires them, the fallback may fail on that alone. |
| Baseline | whisper.cpp tiny.en and base.en, Silero VAD | MIT for whisper.cpp; model-card licence tags disagree [U] | The comparison every reviewer will ask for. With 2 s chunks, each wrote the word "you" 7 times on the synthetic `music30` clip — Silero passed synthesised music as speech — about 140 false words per 10 minutes on that clip, against criterion 5's 1 [M, dev host]. |
| Optional | Moonshine v2 streaming | MIT | Own C API; not a streaming model in sherpa-onnx; revises text. |
| Measure only | Kroko 2025-08-06 | CC-BY-SA community; commercial tier sold separately | Not shippable by us as published. |
| Measure only, licence-blocked | NeMo fast-conformer 480 ms export | NGC Terms of Use (NOT CC-BY) | Redistribution terms not read. |

One correction to the report *(departs from the report, §6.1)*: the report
says sherpa-onnx publishes only a 160 ms export of Nemotron 3.5 and that a
larger-chunk export would be our own work. That is wrong. On 2026-12-11 the
`sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-560ms-int8-2026-06-11.tar.bz2`
release asset answered HTTP 200 with 475,271,763 bytes; `spikes/asr/manifest.tsv`
pins it and notes that 80, 320 and 1120 ms exports are also published. No export work
is needed. It also changes the report's "net" licence conclusion: the
Zipformer is no longer the only cheap candidate with a permissive licence —
Nemotron 3.5 at 560 ms costs about the same as Nemotron EN on the dev host and
is under OpenMDW-1.1 [M, dev host]. It is the size of a 0.6B model (RSS
972–1000 MB for every Nemotron [M]), so whether it fits an N100 is the same
open question as Nemotron EN's.

**Build vs reuse, by layer.**

| Layer | Decision |
|---|---|
| Inference (acoustic model, decoder) | **Reuse, never build.** sherpa-onnx C API with a pinned model, in a native child process. No training, no fine-tuning. |
| Native packaging | **Reuse prebuilt** (OPEN item (d)): official sherpa-onnx and onnxruntime release archives pinned by sha256, mirrored offline, licences recorded. No decision forbids pinned prebuilt native binaries; the image already ships distro GStreamer (`deploy/docker/Dockerfile:75-82`) that D5 and D25 depend on. Building onnxruntime offline means vendoring its CMake-fetched dependencies under a Python build driver, and CI has no Python (D29). |
| Python streaming servers (WhisperLiveKit, SimulStreaming, WhisperLive) | **Rejected for the appliance**: Python and torch at runtime, runtime model/VAD downloads, size, and debug flags that write content to disk. Test benches only. |
| PCM tap, `pcm-tap.sock`, resampler | **Build.** |
| `openaccessbridge-asr` supervisor, engine contract, stream policy | **Build** (pure Go, `CGO_ENABLED=0` as everywhere — `Makefile:32`). |
| Formatter, roll-up, Latin-1 mapping | **Build.** Nothing off the shelf does it. |
| Hub ownership, arbiter, readiness, warnings, invariants | **Build.** Testable in CI against a pure-Go fake engine before any model is chosen. |
| Model delivery | **Build**: a signed model-bundle kind with a streaming verifier. Update payloads are capped at 512 MiB (`internal/update/bundle.go:60`) and read whole into RAM (`internal/update/service.go:177`). Unpacked, Nemotron EN is ~662 MB; its published archive is 463,945,051 bytes (HTTP 200, 2026-12-11). Which one a bundle carries is part of that design. It touches the path D32 treats as security-critical, so it gets its own decision and tests. |

**A fourth process, with its own uid.** `openaccessbridge-asr`, supervised like
the others (§3.5, `buildplan.md:156-171`), liveness as a fourth
`ProcessLiveness` (`internal/model/readiness.go:245-266`).

- **Never inside media or core.** An out-of-memory or a crash in a ~1 GB model
  (Nemotron models: RSS 972–1000 MB [M, dev host]) must not be able to take HI delivery
  or the caption lease with it. That is §3.5's reason for three processes,
  applied to a fourth.
- **Its own uid, and a primary group that is NOT `openaccessbridge`.** Core and
  media both run as `openaccessbridge` (`deploy/systemd/openaccessbridge-{core,media}.service`),
  and the root firewall helper's socket admits any peer whose PRIMARY gid is
  `openaccessbridge` (`cmd/openaccessbridge-firewall/main.go:142`,
  `internal/ipc/ipc.go:103-110`). A C++ inference runtime parsing audio is the
  largest new attack surface in this plan; it must reach neither the raw-audio
  socket of another process nor the firewall helper. asr gets a dedicated uid
  and group *(departs from the report, §12.3, which gave it its own uid but not
  a primary group other than `openaccessbridge`)*, and an invariant asserts
  that asr cannot reach the firewall socket.
- **Where asr's sockets live.** Not in `/run/openaccessbridge`: that directory
  is `RuntimeDirectoryMode=0770` (`deploy/systemd/openaccessbridge-media.service:24-25`),
  so a uid and group outside `openaccessbridge` cannot enter it. Adding
  `SupplementaryGroups=openaccessbridge` to asr would let it in, but would also
  give it filesystem access to the firewall socket (mode 0660,
  `cmd/openaccessbridge-firewall/main.go:140`), leaving the primary-gid peer
  check as the only barrier — rejected. Proposed instead: asr listens on every
  socket it uses, in its own runtime directory (`/run/openaccessbridge-asr`,
  owned by asr's uid and group); core and media connect in, reached by a
  supplementary group on core and media, and asr admits them by their primary
  gid. asr then never connects to anything. Phase 2 confirms it, and specifies
  the compose equivalent (today all three containers share one tmpfs,
  `deploy/docker/docker-compose.yml:184-186`).
- **Transport:** a binary `pcm-tap.sock` for audio (48 kHz S16 mono is
  96 KB/s; the JSON IPC's scanner caps lines at 1 MiB, `internal/ipc/ipc.go:363`),
  resampled 3:1 inside asr. Control is `asr.configure|start|stop|status`
  request/response in `internal/ipc/asr.go`; text goes to core as pushed
  `asr.caption` messages, not by polling, because the 2 s status poll
  (`cmd/openaccessbridge-core/status.go:29`) is far too slow. The report had asr
  calling `Client.Send` (`ipc.go:440`) on a core socket; with asr listening and
  core connecting in (above), asr pushes on the connection core opened, and
  Phase 2 picks the framing.
  `ASRConfig` carries `model_id` and `model_sha256`, and a mismatch is a refusal,
  not a warning. `ASRState` carries counts only.
- **The tap.** `StreamConfig.Tap` with a non-blocking `Offer`, placed beside
  `s.deliver` (`internal/audio/pipeline/pipeline.go:282`) so it runs whether or
  not `Delivery` is set. The queue is bounded (~0.5 s) and **drop-oldest, written
  by us**: the existing `WritePCM` drops the NEWEST buffer
  (`internal/audio/encode/stream.go:220-230`) and is not a model to copy. Any tap
  drop forces the stream reset and `[...]` below. The tap registry lives on the
  media manager so it survives `configure`.
- **HI always wins.** asr runs with a lower `CPUWeight` and `Nice`, an
  `AllowedCPUs` set that leaves at least one core to media, a capped thread
  count and a `MemoryMax`. If media's `FramesDropped` rises while asr runs, asr
  is stopped and says why. The transcript is the expendable one of the two.

**The engine-child contract (stdin/stdout).** asr runs the engine as a child,
following the D25 `gst-launch` pattern, so the Go binaries never link native
code.

- **stdin:** raw 16 kHz S16LE mono PCM, nothing else.
- **stdout:** JSON Lines, one object per line, of three kinds:
  - `{"t":"ready","engine":"…","version":"…","revises":false}` once at start.
    `revises` declares whether the engine can change text it has already
    emitted.
  - `{"t":"text","seg":N,"a0":ms,"a1":ms,"text":"…","conf":x}` for each update,
    where `seg` is the segment number, `a0`/`a1` its audio-time span, and `text`
    the segment so far. The update that ends a segment also carries its end
    reason, `"reason":"silence"`, `"forced"` (rule 3's length limit; inferred:
    sherpa-onnx does not report which endpoint rule fired,
    `punct_policy.end_reason`) or `"eof"`; the client starts a new line only
    after `silence` (presentation section).
  - `{"t":"stats","cpu_ms":…,"rss":…,"rtf":…}` periodically.
  A child that declared `revises:false` and emits an update that is not a prefix
  extension of the segment's previous text — **compared as displayed, casing
  and punctuation included** — has broken the contract; that is counted and
  warned, not silently accepted. A transducer with the separate punctuation
  model rewrites casing and punctuation (budget section), so as measured it
  must declare `revises:true` unless a freeze policy makes it append-only. The
  adopted `freeze-append` policy does, by construction, and declares
  `revises:false`. The spike's engine (`spikes/asr/engines/sherpa_engine.py`)
  speaks a different stdout protocol (`ev`/`seg`/`final`/`text`; no
  `a0`/`a1`, no `conf`; an end line carries `reason`: `silence`, `forced` or
  `eof`) and declares `revises` once in its `ready` line, as its punctuation
  mode's own declaration (`false` for `freeze-append` and no punctuation,
  `true` for `every`, `endpoint` and the provisional freeze modes); the harness flags `UNDECLARED_REVISIONS` and
  `PREFIX_VIOLATION` against that declaration. This contract is what Phase
  3's child implements. `conf` is only useful if Phase 1 shows confidence tracks errors
  (states section).
- **stderr is discarded, or reduced to an error class.** The 512-byte
  `tailWriter` (`internal/audio/encode/stream.go:150,399-416`) must not be
  reused: engine stderr can contain dialogue.
- **Death:** the supervisor restarts the child with backoff and raises
  `asr_engine_failed`; patrons see the existing unavailable state. The child has
  no network and writes no files.
- Model files are hashed by the supervisor before launch; the child is never
  handed an unverified model.

**Stream policy inside asr.**

- **Endpoint and reset.** The research benchmarks ran with endpoint detection
  OFF on 30–60 s clips. Proposed starting point: sherpa-onnx's default endpoint
  rules (2.4 s trailing silence with nothing decoded, 1.2 s after decoded text,
  20 s maximum utterance — the `from_transducer` defaults in the 2.0.4 Python
  API [P, `sherpa_onnx/online_recognizer.py:202-204`]), the stream reset at each
  endpoint, and a reset also at skip-to-live and at every composition boundary.
  The harness baseline ran the Zipformer+punct with these rules for 10 minutes
  in one process [M, 10 min, dev host, unverified refs; causes not isolated]:
  - WER **12.2%**, against 7.7% for the same clips one per process. Turning
    rule 3 off (300 s) gave 12.0%, so the 20 s forced reset is not the cause;
    the clips were joined with no silence, rule-2 resets and carried state are
    the remaining suspects.
  - Word lag did not drift over the 10 minutes; CPU held at 0.69–0.71 cores.
    Display-stable p95 (`--punct-mode every`), by 2-minute window, was 2.63 s
    in the first window and 3.26–3.49 s in every later one: the first window
    is the low one, not the start of an upward trend.
  - RSS rose steadily, a slope of 44–57 MB/h. Ten minutes cannot tell a leak
    from warm-up.
  - The 3 h Phase 1 run measures errors near resets, RSS growth and lag drift,
    and these defaults change on that evidence.
- **Skip-to-live** is an explicit stream reset plus a visible `[...]` and a
  `skipped_audio_ms` count, never a silent drop: a streaming model carries state
  between chunks, and dropping audio mid-stream corrupts it.
- **Verbatim, no word filter.** No hallucination string list and no profanity
  filter: a filter would delete real dialogue silently, and a word list is a
  content judgement the appliance has no business making. Hallucination is
  handled upstream by gating (music/audio-event gating stays in v1, because the
  non-speech evidence for transducers is synthetic), and is measured by Phase 1
  criterion 5. *(2026-12-13: on real score, effects and crowd recordings the
  ungated primary wrote 1 word in 645 s [M, dev host]. That is still not film
  audio, and whether v1 keeps a gate is now the owner's call, not yet made:
  see the gate's status below.)* Invented words, including invented profanity, are covered by
  "Will contain errors" — disclosed, not hidden. Verbatim versus a profanity
  filter is a content decision for the owner: OPEN item (f), default verbatim.
  A Whisper mode, if one is ever added, needs its own decision on this.
- **The gate holds back words only when nobody is speaking** *(added
  2026-12-13, owner-agreed)*. Film score runs under most dialogue, so music
  being present is never, by itself, a reason to drop words; a gate that went
  quiet on music would blank much of a film, silently. The gate's job is
  narrower: hold back words the engine writes while no speech is detected
  (score alone, effects, crowd).
  - **It decides what is shown, not what the engine hears.** The engine keeps
    decoding all the audio; cutting audio out of its input corrupts its state
    (skip-to-live, above).
  - **When in doubt, show.** A held-back line a deaf patron needed costs more
    than a stray false word, which "Will contain errors" already discloses. If
    the gate has not decided by its deadline, the words are shown. Where the
    threshold sits between criterion 5 (false words) and words held back during
    speech is measured, not guessed.
  - **Its delay and CPU count.** The time the gate waits before deciding is
    inside the word-lag budget (criterion 1), and its compute is inside
    criterion 2.
  - **Its cost is reported as plainly as its benefit.** Beside criterion 5's
    false words on non-speech, Phase 1 reports the reference words the gate
    held back during speech, overall and for dialogue over music at each music
    level, and criterion 4's accuracy is reported the same way, gate on.
  - **Songs with lyrics are a separate question.** Singing can look like speech
    to a detector; whatever the gate does with lyrics is reported in its own
    column (criterion 5) and disclosed (losses, above).
  - **Status (2026-12-13): built in the spike and measured on the dev host;
    the owner has not accepted any gate.** After the D=1 run the owner asked
    for one change, a 1.6 s deadline, and for it to be committed ("try the
    1.6 s fix, then commit"); that is not a decision to adopt a gate. The
    gate runs inside the spike's engine child (`spikes/asr/engines/event_gate.py`,
    `gate_scorer.py`; presets `zipformer-en-int8+punct-phase1+gate-vad`,
    `+gate-zsat`, `+gate-cedt`, `+gate-vad-zsat`). A word is held only when
    every detector has finished with it and none heard speech; an undecided
    word is shown at its deadline; with the gate off the child's output is
    unchanged. It was measured against a decision rule written before the
    data (proposed by engineering, `spikes/asr/README.md` "Music gate:
    procedure") on `corpus-gate`: 645 s of real score, effects and crowd, 170 s
    of songs, and 15 **synthetic** mixes of three clean speech clips over three
    real instrumental beds at clean to 0 dB — not film audio, not a real HI
    capture (B3), and not the dialogue-weighted mix a cinema HI feed is; every
    reference a machine draft (`spikes/asr/BASELINE.md`, "Music gate"). [M, dev
    host, unverified refs]:
    - **Outcome (b): the ungated transducer already meets criterion 5 on this
      material, so the gate's benefit is unmeasured here** — by one word's
      margin: 1 false word in 645 s (0.93 per 10 minutes); a second would
      fail. Score alone is 2.00 per 10 minutes (1 word in 300 s); the pass
      rests on 345 s of effects and crowd with no words.
    - **The configuration a gate would use:** `+gate-vad` (Silero v6.2) with
      SV=0.5, PRE=0.6, **POST=0.3**, **D=1.6**, now the preset's default, so
      the preset is the measured configuration. Measured first at D=1: it
      lost 0 of 1240 reference words at every music level, added 0.00 s to
      display-stable p95 (0.83 / 1.35 s, identical to ungated), and cost
      0.025 core-s per audio-second inside the engine process (0.66 → 0.68);
      `revises:false` held with 0 prefix violations. It held nothing on
      non-speech: the one false word was a segment's last word, closed by the
      endpoint 1.63 s after its token, after its 1 s deadline, so it was
      shown. It held 10 of 181 sung words.
    - **D=1.6 is post hoc** (chosen after the D=1 run, for that one word).
      Re-measured in real time with the preset as it now is, no --gate-opts
      override: the word was held, so 0 words showed on 645 s of non-speech
      (0.93 → 0.00 per 10 minutes; G2 stays unmeasured under the rule,
      since the ungated control already met criterion 5); still 0 of 1240 reference words lost, 0.00 s added
      display-stable p95, 0.0255 core-s per audio-second; 14 of 181 sung words
      held; replay `verify` 31 of 31. Its one demonstrated benefit is the
      word that motivated it. POST=0.3 is post hoc too: in offline replay
      POST=0 held 1 of 141 and 3 of 107 reference words at 0 dB (split A and
      B), and POST=0.3 was selected on part of the same corpus.
    - **Open, for the owner:** whether Phase 1 carries a gate at all. The
      reason to keep one — score at film levels, effects under dialogue, full
      songs — is material this corpus lacks.
- **Cue ids: one per segment, and the previous segment is hidden explicitly**
  *(departs from the report, §12.4, which had "one id per roll-up line" and
  described the logging wrongly)*. The server does not know where the client
  breaks lines, so the unit is the endpoint-delimited segment (at most ~20 s by
  rule 3), and every update to a segment keeps its id. How the code behaves
  today [R]: cue ids are `ResourceID@StartMS` (`internal/caption/fanout/hub.go:171`);
  when one visible cue replaces another, the hub calls only
  `Observe(newID, true)` (`hub.go:195-202`); and the tracker writes an event
  only on a hide (`internal/logging/cuevisibility.go:76-100`). So an id per
  update would **not** log per update; instead every id would pile up in the
  tracker's `shown` map until `Blank()` at show end, which would then write
  them all with show-end durations. One id per segment has the same leak,
  because roll-up keeps earlier segments on screen and nothing hides them.
  Therefore: the ASR path publishes an explicit hide of the previous segment's
  id when a new segment starts (the event then records how long that segment
  was the newest), or bypasses visibility tracking altogether; Phase 2 picks
  one. The 3 h run counts the events and the map's size.
- **The roll-up history lives on the client.** The hub holds one cue per
  language (`hub.go:167-172`); it sends the current segment and its updates,
  and the client keeps the earlier segments for the three rows and the
  scrollback, in memory only. A patron who joins mid-show sees text from the
  current segment on.

**§9.4 content rules apply in full** (`buildplan.md:700-728`). Transcript text,
hypotheses and audio buffers live in memory only and are purged at show end;
no debug WAVs, no transcript files, engine debug off. The unit carries the
existing hardening (`PrivateTmp`, `LimitCORE=0`) plus `MemorySwapMax=0` (swap is
persistent disk), `PrivateNetwork=yes` and `RestrictAddressFamilies=AF_UNIX`.
**None of these three is tested**: no unit in `deploy/systemd/` uses
`PrivateNetwork` or `MemorySwapMax` today, and D46 runs containers, not
systemd units, and never touches either directive. Phase 2 must confirm that
asr's Unix sockets stay reachable under them, and must say how the compose
service gets the same isolation — D46's containers share one network
namespace, so the candidate is `network_mode: none` for the asr container with
its sockets on a volume, also untested. Redaction is by key name
(`internal/logging/redact.go:16-38`), so an error from parsing the child's
JSONL, logged under `err`, could carry dialogue: an invariant plants transcript
text through every error path, next to `TestInvariant_NoContentInLogs`
(`internal/invariants/invariants_test.go:154`). Further invariants: four-process
separation, asr cannot reach the firewall socket, ASR never sets caption
readiness, and the DCP owner beats ASR.

**Profile gating: two layers, kept apart.** Eligibility needs "the profile
allows it AND an operator has enabled it", and those are different things.

- **Profile permission** is a capability fixed per profile, like
  `AllowPacketCapture` (`internal/deploy/profiles.go:35`, set per profile at
  `:58`, `:76`, `:92`, `:111`). A profile that does not allow it can never serve
  it, whatever an operator sets, short of a code or profile change.
- **Operator enable** is a setting with a writer (the invariant that a setting
  with a reader has a writer applies), with a per-profile default.

Proposed (OPEN item (b)):

| Profile | Permission (`AllowLiveTranscription`) | Operator-enable default |
|---|---|---|
| Lab | allowed | ON |
| Booth Diagnostic | allowed | ON |
| Patron-Facing | allowed | **OFF** |
| Low-Cost Replacement | allowed | **OFF** |

Said plainly, because it is a product decision and not a footnote: **in
Patron-Facing and Low-Cost Replacement, v1 serves patrons a transcript only
after an operator turns it on**, and until then the deployments where patrons
actually are get nothing. "ON" in Lab and Booth Diagnostic means the setting
starts on; the transcript still appears only when an activation path below
holds. Booth Diagnostic is a shippable product (`profiles.go:65`) and has a
patron client cap (D11: 25), so with this default anyone on its patron page
can see the transcript once a path holds; the record does not assume a booth
profile has no patrons. Low-Cost Replacement
still cannot ship to a venue before Phase 9 (§12.4). If the owner prefers that
the patron-facing profiles cannot serve it at all in v1, the permission column
becomes "not allowed" there, and the consequence is "never, without a code
change". `CaptionReady()` never becomes true from ASR; a separate
`TranscriptionReady` sits beside it, and the pre-show checklist
(`internal/readiness/checklist.go:215-232`) gains transcript items next to the
caption ones.

**OPEN items for the product owner, each with the default this record uses.**
On 2026-12-11 the owner accepted the defaults for (a), (b), (c), (d) and (f);
they are decisions now. On 2026-12-14 the owner set (e); only its engineering
detail remains.

| # | Decision | Default | Consequence of the default |
|---|---|---|---|
| (a) | Patron-facing name | "Automatic transcript", with the missing-content hint | None to buildplan vocabulary; "captions" stays reserved for caption-grade content (§5.4, D40, 28 CFR 36.303(g)(1)(v)). |
| (b) | On by default in Patron-Facing / Low-Cost Replacement? | Allowed by every profile; operator-enable default OFF in Patron-Facing and Low-Cost Replacement, ON in Lab and Booth Diagnostic (profile gating above) | In Patron-Facing and Low-Cost Replacement, v1 serves patrons only after an operator turns it on. |
| (c) | Hardware SKU | N100; **N305 if Nemotron EN wins Phase 1** | Basis [E, this record's, from the dev-host harness]: Nemotron EN measured 1.04 core-s per audio-second at RTF 0.43 on 2 threads [M, dev host]. If the N100 is 2–2.5× slower than this host (the research's pessimistic track), that becomes ~2.1–2.6 core-s/s at RTF ~0.9–1.1 — over both criterion-2 caps, with little left for media. If the N100 matches this host, it fits. Which holds is unknown in both directions (AVX-VNNI against single-channel memory). |
| (d) | Native packaging | Pin official prebuilt sherpa-onnx/onnxruntime archives by sha256, mirrored offline (days) | From source instead: about 3–5 more weeks [E]. |
| (e) | Phase 1 accuracy pass threshold | **Phase 1 does not run until a threshold is recorded.** There is no numeric default. **Set by the owner 2026-12-14: T = 95% word accuracy (WER ≤ 5%)**, 1 − WER as the harness scores it, pooled over all speech words. Same day, the owner chose the proposal's recommendations for the rest (`docs/research/asr-accuracy-threshold.md`): **every** configuration declared before step 5 is judged, each PASS only if its one-sided 99% lower bound (the owner's choice: "99% instead of 95% confidence"; 1 − 0.05/k if more than 5 are declared, k = the number declared), from resampling whole films, is ≥ 95%; FAIL if the upper bound is below; **UNDECIDED is a no-go, with no extension**; at least **40 films**, a film counting as one source, **three music levels** with at least **12 films** contributing to each; **guards**: each level's point estimate ≥ 90%, and `gate_held_lost_share` ≤ 1% pooled if a gate ships. Scored in clips mode, the only mode the harness can judge this way; continuous running is reported beside it. Still to fix, with the corpus and before step 5 (the thread sweep): the music-level bands and how a person assigns them, the cap on reference words per film, and Part 2 of the decision line (hashes of `metrics.py` and the corpus specification, the bootstrap seed, threads = the lowest count meeting criterion 2). The harness computes this rule from a frozen rule file, whose sha256 is to be recorded here before step 5, written as "judged rule sha256" followed by the hex in backticks; the judge refuses any other rule file (`spikes/asr/harness/judge.py`, built 2026-12-14, rehearsed on dev-host rows only). *(Corrected 2026-12-14: this row first read "1 − 0.05/k (… 99% for up to 5)", which at k = 2 also reads as 97.5%. The owner chose 99%; the judge applies max(1 − 0.05/k, 99%).)* | Nothing is measured on the N100 until the whole rule is written down. The result is reported next to the 98–99% live-caption norms (FCC worked example 99%, Ofcom NER 98%) whatever the threshold. |
| (f) | Verbatim, or a profanity filter? | Verbatim: no word filter | Real profanity is shown as spoken, and profanity the engine invents is shown too, covered by the "Will contain errors" hint. A filter would silently delete real dialogue. |

**The plan, with gates.** Effort is an estimate [E]: about 10–15 engineer-weeks
to a lab-grade feature with prebuilt packaging. The phase table below sums to
about 9–13.5 weeks; the remaining ~1 week is the long-show, analog-input and
level tests (report §9.5). Overlapping Phases 1 and 2 shortens calendar time,
not effort. Field validation waits on B3.

| Phase | Work | Gate |
|---|---|---|
| 0 — this record (~2 days) | D47 | The three sign-offs at the top. Item 1 and the defaults signed 2026-12-11; item 2 set 2026-12-14; item 3 signed 2026-12-17. |
| 1 — measurement spike (2–3 weeks) | The harness in `spikes/asr/` (built; dev-host baseline in `spikes/asr/BASELINE.md`, re-run after its review's fixes: CPU counted to process exit and reported on speech items only, references bound to their audio by sha256 and refused when invalid even with `--allow-unverified-refs`, lyrics reported apart from criterion 5, and the appliance's `FramesDropped` read from the media log with `--appliance-log` — no appliance ran under the baseline; in the step 6 rehearsal of 2026-12-14 it parsed but read 0 lines, because media logs nothing in steady state, so its zero means "none logged". Still missing: a spin-free CPU figure, because sherpa-onnx 2.0.4 exposes no spin control, and the cost of a C engine child, because the spike's sherpa child is Python). Idle N100 (check `avx_vnni` and memory configuration); load of 2× opusenc at 10 ms (D25), Pion SRTP fan-out to **100 clients** (the D11 cap of Low-Cost Replacement, the worst case), and WebSocket fan-out — generated by `cmd/patron-loadgen` (built 2026-12-14; on the dev host, on the same host as a scratch appliance, it held 100 audio + 100 caption clients for 11 minutes with no RTP packet lost, had the 101st of each refused once at the cap, got 100 patrons joining at once all connected, and carried a rehearsal of step 6, whose two under-load rows the harness's after-run check, `rescore.py --load-report`, finds held at 100 + 100 over each row and a report window past it — evidence that the tool and the procedure work, not of N100 headroom [M, dev host, not the N100]; on the N100 it runs on a separate machine on the patron network, `spikes/asr/README.md` step 6). Media and asr share cores, unpinned, as they would on the appliance. Shortlist above. Corpus: licensed film-like dialogue over music with human references, human-verified word timings, and human-verified punctuation and casing; a non-speech reel; a foreign-language clip; an analog-input and level set. **Deliverables before the go decision:** the punctuation freeze policy — delivered 2026-12-11: `freeze-append`, presets `zipformer-en-int8+punct-phase1` (M=1 L=8 H=0.8 s, primary) and `zipformer-en-int8+punct-phase1-fast` (M=0, fallback), both `SEGCAP=1`, with punctuation quality re-judged on the licensed corpus (budget section) — and a named music/audio-event gate that holds words back only when no speech is detected (music alone never drops words), whose CPU and lag are counted inside criteria 1 and 2 — built 2026-12-13 inside the spike's engine child and measured on the dev host against synthetic mixes (`spikes/asr/BASELINE.md`, "Music gate"): outcome (b), the ungated transducer already meets criterion 5 there by one word's margin, so the gate's benefit is unmeasured; the configuration a gate would use is `+gate-vad` SV=0.5 POST=0.3 (0 reference words held, 0.025 core-s per audio-second) [M, dev host, unverified refs]; whether Phase 1 keeps a gate is the owner's call, not yet made (gate status, stream policy section). | **Go only if all six hold for at least one model:** (1) word lag p50 ≤ 1.5 s, p95 ≤ 2.5 s, display-stable for any configuration that rewrites shown text, with the count of reference words the engine never matched reported beside it; (2) ASR steady-state CPU ≤ 2.0 core-seconds per audio-second AND RTF ≤ 0.5 at its thread count, on speech, counted to process exit, gate included, with no lag drift over a 3 h run; (3) the HI path stays within D10 with zero added frame drops; (4) word accuracy on the licensed corpus with human references, gate on, reported next to 98–99%, meets the threshold set beforehand — reported overall and separately for dialogue over music at each music level, with the reference words the gate held back during speech counted beside it; (5) false words on the non-speech reel ≤ 1 per 10 minutes after the gate (songs with lyrics reported separately); (6) model licence cleared for commercial redistribution by someone qualified to review it. **What Phase 1 can actually measure for 1, 3 and 5:** (1) word lag to engine output, plus the hop from a stand-in WebSocket sender to a phone on the same Wi-Fi measured separately, judged on the sum and labelled as a sum — the true end-to-end figure is re-measured at the Phase 3 gate; (3) a proxy, labelled as one: the media process's `FramesDropped` (`internal/audio/encode/stream.go:75-77`) and status before and after every run, plus encoder-path delay — D10 is glass-to-ear and needs the §11.4 loopback rig, which waits on B3; (5) is judged after the gate if Phase 1 keeps one, and on the ungated transducer if not; the gate exists in the spike, but on the dev-host corpus its benefit was unmeasured, because the ungated transducer already wrote only 1 word in 645 s of real non-speech [M, dev host]. Also measured, not a go criterion: whether per-segment confidence separates bad text from good (states section). No-go options: an N305 SKU, accept a Whisper-class ~2–3 s budget, or stop. |
| 2 — integration with a fake engine (3–5 weeks; can overlap 1) | Tap, `pcm-tap.sock`, asr supervisor and uid, resampler, pure-Go fake engine, hub ownership and `source`/`lag_ms`/end-reason fields, arbiter, readiness and warnings, formatter, systemd unit and compose service, invariants. | CI green with the new invariants; fake-engine path lag ≤ 100 ms [E target]. |
| 3 — real engine (2–3 weeks) | Pinned prebuilt sherpa-onnx/onnxruntime for amd64 and arm64, engine child, multi-arch Docker and CI stage, signed model-bundle kind with streaming verifier. | Offline build reproduces; sha-verified model loads; end-to-end lag on recorded speech within ±20% of Phase 1 [E]. |
| 4 — patron UX and staff tools (1.5–2 weeks) | Grade, hint and states; client-side layout; append-only screen-reader region; scrollback; staff acknowledgement. | Deaf and hard-of-hearing usability session; screen-reader and braille check; test at maximum A+; labelling review against §5.4 and D40. |
| 5 — real HI and field (after B3, inside Phase 9) | Live HI capture in an auditorium; ACSP activation on the target server; legal review of positioning. | Field word lag and accuracy within this budget; no HI regressions; legal sign-off. |

**What is not proven.** Said plainly, because every number above invites more
trust than it has earned.

- **Nothing was measured on an N100, an N305, a Pi 5, or a real film HI mix.**
  There is no real HI capture at all yet (B3); media refuses real capture
  devices in this build (`cmd/openaccessbridge-media/main.go:251-255`).
- **No latency figure is a word lag as defined.** The harness baseline measures
  compute-included lag, with p95, for every primary, licence-fallback and
  baseline candidate (Moonshine has no adapter; Kroko and NeMo-480 were not
  run), including Nemotron EN 560 ms and the punctuation model — but on the dev host, to engine
  output only (not to a phone), and against machine-drafted word timings that
  nobody has checked; swapping one machine reference for another halved or
  doubled the research's figures.
- **The primary candidate's punctuation is adopted, not proven good.** As
  first measured (`--punct-mode every`), Zipformer+punct's display-stable p95
  is 3.14 s in continuous running, over 2.5 s, because the punctuation model
  rewrites shown text (up to 18.5 s later). The adopted append-only
  `freeze-append` policy brings that p95 to 1.25–1.43 s, with nothing
  rewritten [M, dev host, unverified refs; 2026-12-11]. The owner adopted it
  for Phase 1 knowing that the primary fails the rule's punctuation-quality
  gate read strictly, and the fallback under either reading (budget section). That gate is itself a proxy: scored against
  machine-drafted punctuation, on 18 sentence ends and 19 commas repeated
  about five times, from clean read and spoken English, not film dialogue.
  Phase 1 re-judges punctuation quality against human-verified punctuation
  and casing. Every one of these figures rests on the dev host and on
  unverified references. The cause of the original failure, rewriting text
  already shown, does not.
- **Accuracy evidence is anecdotal**: three clean speech clips in the harness
  (WER 7.1–14.5%), one an audiobook reading that may be in the Zipformer's
  training data (LibriVox/LibriSpeech), all scored against machine references;
  plus the research's clip scored against another ASR's output. Differences of
  a few words out of 248 are noise. It cannot rank the candidates on film
  dialogue over music.
- **Non-speech evidence for transducers is thin, and none of it is film
  audio.** No transducer wrote a word on the baseline's four synthetic clips.
  On 645 s of real score, effects and crowd recordings (2026-12-13), the
  primary wrote 1 word, gated or not: 0.93 per 10 minutes, under criterion 5
  by one word, and 2.00 on score alone [M, dev host]. Three real songs drew
  181 words. No film score at film levels, no effects bed under dialogue and
  no real HI mix has been through any transducer.
- **The gate is built, but its benefit is unmeasured.** On the dev-host
  corpus it held no word on speech and none on non-speech, because the
  ungated transducer left it almost nothing to hold; its measured cost (0
  reference words held, 0.025 core-s per audio-second) belongs to POST=0.3
  only, chosen on part of the same synthetic-mix corpus [M, dev host,
  unverified refs]. Whether Phase 1 keeps it is the owner's call.
- **Append-only holds for greedy decoding of words in the saved runs**, not as
  a property guaranteed by any engine's documentation — and not for the
  punctuation model's casing and punctuation, which it rewrites.
- **CPU figures are approximate even on the dev host.** The harness now counts
  CPU to process exit and on speech items only, but worker threads spinning
  while they wait (onnxruntime for the sherpa engines, ggml for whisper.cpp;
  sherpa-onnx 2.0.4 exposes no switch) are inside every figure, and so, for
  the sherpa engines, is the Python child's own 10 ms loop. Most of the extra
  core-seconds at higher thread counts look like spinning, not work [E, from
  `spikes/asr/BASELINE.md` observation 3]. Measured core-seconds exceed
  RTF × threads for every sherpa row (Nemotron EN, 4 threads: 1.49 against
  1.24), so RTF × threads is not an upper bound.
- **N100 scaling is unknown in both directions**: AVX-VNNI (favours int8 on the
  N100; Intel's spec sheet does not list it) against single-channel memory
  (penalises a ~650 MB encoder).
- **Long-show behaviour is barely tested**: one 10-minute continuous run
  (WER 12.2% against 7.7% per clip; RSS +44–57 MB/h; no word-lag drift;
  display-stable p95 2.63 s in the first 2-minute window, 3.26–3.49 s after)
  [M, dev host, unverified refs]. Endpoint resets over hours, context loss, RSS and lag drift,
  thermals in a fanless box, and log volume over 2–3 h are untested.
- **Media load on the dev host proves nothing about the N100**: in the
  baseline, media and the engine ran on separate pinned physical cores, so
  "media kept real time" was guaranteed by the setup, and Pion and WebSocket
  fan-out were not generated. A later rehearsal of step 6 (2026-12-14)
  generated both with `cmd/patron-loadgen`, 100 + 100 clients, and the
  Zipformer primary's lag and WER were unchanged on two short clips with 2–5%
  more CPU [M, dev host, unverified refs]; but the generator ran on the
  appliance's host, the engine and the appliance shared eight logical CPUs
  (twice an N100's four), the clips were 11 s and 60 s, and no network was in
  the path.
  It shows the procedure works, not that four N100 cores hold media at the
  cap and the engine together.
- **Whether any engine's confidence tracks its errors** is untested, and the
  low-confidence state depends on it.
- **No patron has used it.** Reading rate, the transcript running seconds behind
  HI audio for patrons using both, and whether "Automatic transcript" reads as
  intended are Phase 4 questions.
- **The legal position is a reading, not advice.** The Phase 9 review has not
  happened; CRTC 2026-98 and Ofcom's primary text were not read; the NVIDIA Open
  Model License has not been reviewed by anyone qualified to.
- **ACSP behaviour for a CPL with no auxiliary resources** — whether a server
  announces it, and how — is unknown until B1.

---

## D48 — Any input the OS can record from is an audio input, and one reader shares it (§6.1, §6.5)

**Context.** Media could list sound cards and open none; every stream ran a test
tone. The owner asked to hear a real HI/VI feed on a machine with a line input
(left = HI, right = VI-N), and for the code to address anything the operating
system can read as an audio input, so it carries over to other machines.

**Decision.**

1. **Inputs have addresses.** `input_device_id` is a detected identifier
   (`by-id:`, `by-path:`, `card-id:`), `alsa:<PCM name>` or `pulse:<source>`,
   each optionally with channels: `[3]` or `[3,4]`. Detected identifiers remain
   the recommendation (§6.1); the other two reach what detection cannot
   describe. The parser admits only characters real names use, because the name
   goes into a gst-launch pipeline, and refuses ALSA's `file` and `tee` plugins,
   which record (guardrail #5).
2. **GStreamer reads them**, as a child process like the encoder (D20):
   `alsasrc` or `pulsesrc`, 10 ms periods. It adds one package,
   `gstreamer1.0-alsa`. The channel count is fixed ahead of `audioconvert`,
   which would otherwise mix HI and VI-N together on a wider input.
3. **One reader per input.** A card opens once, and HI, VI-N and the wizard may
   all want it. `capture.Hub` opens it once and gives each its channels.
4. **An absent input is not a refusal.** It is retried every 2 s, its address
   resolved afresh, and reported as Failed with the reason meanwhile. An address
   that can never work is refused when it is configured.
5. **Inputs that run at another rate are converted to 48 kHz.** §6.1 fixes the
   *internal* format; refusing a 44.1 kHz dongle would serve nobody.
6. **A mono mapping on a wider input takes channel 1**, unless told otherwise.

**Found on the way.**

- Asked for a source that does not exist, PipeWire supplies another one and
  reports no error. A `pulse:` source is therefore looked up before it is opened
  and every 5 s after.
- ALSA reports a device the account may not open as "No such file or directory".
  Media checks access itself and says "audio group".
- Core offered the stored input to media only every 15 s, and usually started
  before media was listening, so each start put up to 15 s of test tone on the
  air. It is now offered on the 2 s audio poll.
- Core wrote the test tone's "excellent", and an unplugged input's "failed", into
  `last_qualification`. Only a connected, real input is recorded now.
- Core did not notice a change that touched only `stream_devices`, so a swapped
  second device in a two-device room was not applied.

**Measured (dev host, 2026-12-16).** On-board Line In: 48 kHz, 480-frame periods,
four WebRTC listeners for 30 s with no loss and no dropouts, and recovery after
another program held the card. The feed had gone quiet by then, so channel
separation was shown on a PipeWire monitor source instead: tones 20 dB apart on
left and right read -13.5 and -33.5 dBFS, and swapped with the mapping.

Later the same day the owner played a title and listened to its HI track in a
browser, through the Line In: "sounds clear". The input needed about +21 dB of
gain; at +30 dB loud passages clipped.

**Not shown.** See B3. The title had no VI-N track, so no real narration has been
carried yet. Delay against the picture was not measured.

---

## D49 — The input's level and socket are set on the calibration page and kept by the appliance (§6.4, §10.5)

**Context.** D48 left the input level to `alsamixer` and `alsactl`. The owner:
"The end user will not have the luxury of entering anything into the terminal."

**Decision.**

1. The profile gains `input_settings`: per input, the socket, the level and the
   §6.2 tier. `gain_notes` stays free text.
2. Media sets them through the kernel's control interface directly. No mixer
   program is added to the appliance.
3. They are set before the first sample each time the input opens, and checked
   every 5 s while it runs: boot scripts and desktop sound servers also move
   mixers. A level that cannot be set is reported on the stream.
4. The page changes the level while the meter runs, and whoever is listening
   hears it. A change that is not saved is undone when the run ends.
5. Saving records what the card reports, since the verdict was measured at that
   level. A change of level alone does not restart the streams.
6. One level covers both channels. Boost is used only for levels the card does
   not reach without it.
7. Where the controls cannot be told apart, there is no slider, rather than one
   that might move another input.

**Found on the way.** The tier chosen on the page judged the calibration and was
then dropped. A room saved for both feeds re-opened as HI only. Two-device rooms
had no control on the page. The advice and the summary were light text on white.

**Shown (dev host, ALC1150, 2026-12-16).** Set and saved in a browser. With the
app stopped, the socket, mute, level and boost were all changed; the app restored
them on start, and again after another program moved the level while it ran.

**Not shown.** USB devices: their control names are covered by unit tests only
(B3).

---

## D50 — Staff open the admin pages through a network port of their own (§8.4, §9.1)

**Context.** The admin pages were on the appliance's loopback only, so reaching
them took a screen on the box or an SSH tunnel. The owner: end users have no
terminal. §8.4 already names "a separate wired admin port" as a permitted place
for them in production. The owner approved a separate staff port with a password.

**Decision.**

1. A third port carries the admin pages on TCP 8443, in every profile. Loopback
   stays as it was.
2. The port is the boundary, not the password. The listener is bound to the port
   with `SO_BINDTODEVICE`, because Linux answers for any of its addresses on every
   port: listening on the staff address alone would let in a phone that routes
   that address through the patron port. The ruleset admits 8443 on that port
   only.
3. The patron and theater ports are refused, and so is a port that shares an
   address range with one of them. This is checked again on every posture pass: a
   cable moved to the patrons' network closes the pages.
4. It is chosen on the setup page from the ports the machine has, showing which
   have a cable. `--staff-iface` (`OAB_STAFF_IFACE`) is the installer's default
   for the first visit.
5. A wrong choice must not need a terminal to undo. The old port stays open until
   somebody signs in through the new one, and staff cannot reassign or turn off
   the port they are connected through.
6. Ten wrong passwords from one address mean a minute's wait. Changes are accepted
   only from the appliance's own pages, since a browser sends the saved password
   with requests other sites make.
7. Plain HTTP, as on the patron side (D12). A self-signed certificate would greet
   staff with a full-page warning. The password is therefore readable on the staff
   network, and the page and the README say to use a wired one.

**Considered and left out.** Serving setup on every port of a new appliance for
the first half hour would remove the installer's setting, but it would also put an
unclaimed admin page on the theater's network. IPv6 is not offered: the ruleset
admits no neighbour discovery, so such an address would never answer.

**Found on the way.** Both shipped systemd units blocked `AF_NETLINK`, so core and
media could not look up a network port by name. On a native install with the
patron port set, media would have refused every audio listener and the join QR
would have lost its address. Both units now allow it. The setup page replaced a
refusal's explanation after five seconds.

**Shown (dev host, container namespace, 2026-12-16).** `netns-appliance-test.sh`
has a laptop on the staff port and a phone on the patron network. The laptop gets
in before and after the ruleset loads. The phone does not, although a control
shows its packets for the staff address reach the appliance. The pages close when
the port gains an address on the patrons' network and reopen when it loses it.
The setup page was driven in a browser through a change of port.

**Not shown.** A real appliance with three ports, a native systemd install of the
whole, or a cable really being moved.

## D51 — The app takes captions from the cinema server saved on the setup page (§5.1-5.3)

**Decided 2026-12-17.** Owner asked for it. `acsp.TCPConnector` speaks the protocol
recorded that day (BLOCKERS B1), and core dials the saved server.

1. The saved address is followed while running, within 2 seconds and without a
   restart.
2. A request is answered as it is read, before the app acts on it. The server hangs
   up after 3 seconds and a caption download can take longer. An RPL that then fails
   to load is a dashboard warning; the server is not told.
3. 150 seconds of silence ends the link and redials. The protocol's own limit, the
   lease, is an hour here.
4. "Playing" is taken from Set Output Mode, the only sign the protocol gives.
5. A list in the server's real form is chosen by its Playout ID and counts from its
   own start. The older rule, which chains lists by length, would have shown the
   first film's captions over the second. With no list for the film playing, nothing
   is shown.
6. Captions are downloaded only from the saved server, and the ruleset gains one
   outbound rule: TCP 80, theater port, that address.
7. With `--demo`, which is on by default, phones show the welcome line whenever no
   film supplies captions (owner, 2026-12-17; §5.2 item 3's welcome state): nothing
   playing for 10 seconds, or a film whose caption list is empty. The server is not
   known to tell an uncaptioned film from no film, so the rest of the demo, such as
   "[MUSIC PLAYING]", shows only while no server is saved. The line goes before a
   film's first caption. It does not appear when the link drops mid-film, since it
   would hide that the film's captions had stopped.

**Shown (dev host, one Christie server, one 8-minute film).** Connected mid-film,
146 captions, position within 60 ms of the server's at each update seen, a clean end
and reconnect, with a USL encoder connected at the same time.
A second showing, followed from before its start: the demo gave way to the film's
captions, the position stayed within 2 ms after the first 25 seconds, and the demo
was back 10 seconds after the end. At the start the server reports position 0 twice,
1.4 s apart, so a caption in the first 20 seconds can be a fraction early.

**Not shown.** The "still to see" list in B1, the new rule on an appliance with the
ruleset loaded, or a server that opens the connection itself (refused for now).

## D52 — Staff and patrons may share a network port, if somebody agrees to it (§8.4)

**Decided 2026-12-17.** Owner: the admin and customer pages have to be able to run
on one interface, with a warning. Boxes have two ports at most, so D50's third port
does not exist. This overrides §8.4, which forbids it in the Patron-Facing and
Low-Cost Replacement profiles, and allows administration there only while patrons
are not served.

1. The setup page allows it in every profile, once a box under the warning is
   ticked. The agreement is for that choice of ports and ends when they change.
2. The password is then the only boundary, so the admin pages do not open on the
   patrons' port until one exists. Wrong guesses are limited as before (D50). It
   crosses the patron network unencrypted (D12), which the warnings say.
3. The dashboard warns for as long as it lasts, and the pre-show sheet shows the
   check as failed. Neither blocks: it was chosen. Admin pages that reach patrons by
   a bind address, which nobody chose on the page, still block.
4. Moving staff off the shared port keeps it open until the new one is proven.
5. The theater port is still refused for staff unless it is the patrons' too (D53).
6. The setup page also offers a VPN that is up.

## D53 — One network port for everything, if somebody agrees to it (§9.1)

**Decided 2026-12-17.** Owner: some boxes have one port. The theater and patron zones
are then the same network, which §9.1 forbids in every profile.

1. The setup page allows it once a box under its own warning is ticked. A box with a
   single port has it filled in for all three jobs. The agreement ends when the
   ports are separated again.
2. What is lost: phones and the cinema server are on one network, and their traffic to
   each other never passes through this box. Only the access point can keep them
   apart (a guest network that reaches nothing but this box). The setup page, the
   dashboard and the pre-show sheet say so, and the sheet adds a step: try the
   cinema server's address from a phone.
3. What is kept: nothing is forwarded, every chain denies by default, and this box
   itself talks to the configured cinema server only.
4. Two DIFFERENT ports that turn out to be on one network still block. Nobody chose
   that.
5. A VLAN is still better where the switch and access point can do it: it counts as a
   second port.

## D54 — A start counts when the picture moves, and captions off partway is a pause (§5.5)

**Decided 2026-12-17**, from a pause and a skip on a Christie server. It sends no play
state: captions on means playing, captions off means anything else.

1. It announces a start up to 2.7 s before the picture moves, and captions ran early by
   that much. They now stay at the start position until it repeats that position
   (which it does as the film starts) or sends one that has moved. After 4 s without
   either they run on from the start, so nothing is held back for good. A film that was
   standing partway does not wait: it moved at once each time, and nothing confirmed it.
2. Captions off while a film was playing, or is standing partway through, is a pause.
   Phones say "The film is paused." and the welcome line stays away until the film is
   unloaded. A film waiting at its first frame is still "waiting for the show".
3. If the position keeps moving for 5 s with captions off, it is a film playing
   without them, and phones say that.
4. Servers that do send a play state are not affected.
