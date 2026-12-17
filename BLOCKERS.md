# BLOCKERS

Each hardware/external dependency that cannot be cleared in software on this dev
machine, and exactly what is needed to clear it. Per the kickoff: these are
**stubbed or simulated behind a seam** and the build continues — never faked.

## Hardware / external dependencies (out of scope this run)

### B1. Phase 0A — ACSP wire contract (real cinema server / IMB) [§13 Phase 0A, OPEN #1–4]
- **Needed:** one session against a real cinema server/IMB of the chosen first
  target family, capturing a pcap and answering: TCP-initiation direction; ACSP
  port; endpoint-registration model (auto-discover vs operator-configured IP);
  request framing/PDU structure; RPL locator form; timed-text fetch mechanism;
  whether inbound theater-side firewall rules are needed.
- **Seam in code:** `internal/caption/acsp` wire codec + `model.ACSPInitiation`
  (default Variant A) + the pluggable resource resolver. The simulator
  (`internal/sim`) models PROVISIONAL ISDCF behavior; swapping in the real
  contract is a codec/config change.
- **Clears:** firewall variant choice (§9.1), simulator fidelity (§11.1),
  resolver handlers (§5.3), gate G1.
- **First contact, 2026-12-17 (owner's OK; connect and listen only, nothing sent).**
  A Christie server on the dev host's LAN accepted a TCP connection on port
  **4170** from an unregistered address, so **the ACS opens the connection**
  (Variant A, D6) and the D7 port is right for this family. It spoke first, at
  once, with one 44-byte KLV message, and closed after 3.0 s without a reply:

      06 0e 2b 34 02 05 01 01 02 07 02 02 00 00 00 00   key (byte 12 = 0x02)
      83 00 00 18                                       BER length, 24
      00 00 00 01                                       request id 1
      00 00 00 00 6b 23 ed be                           int64, the server's clock (Unix s)
      43 68 72 69 73 74 69 65 20 44 43 53               "Christie DCS"

  It matches an Announce request; the field names are read from the bytes, not
  from the standard. **Still open:** the reply's layout and every later message.
  The public notes (ISDCF, Hallikainen 2018) give the order of requests and no
  byte layouts, so this needs SMPTE ST 430-10 itself or careful trial against a
  server.
- **Replying, 2026-12-17 (owner's OK, no audience): not solved.** Key bytes 0-10
  are checked as soon as the 20-byte header is in (a wrong one closes there);
  byte 11 (0x03 for the reply is a guess) and the body only once the whole message
  is in. Every complete reply was closed at once, with no other answer: about 900
  connections, covering message numbers 0x00-0x23 with one body, and for 0x03
  some 700 orders and encodings of request id, time, device name, status and
  status text. A wrong message number and a wrong body look the same, so this
  gives no more to steer by. Stop guessing: get the standard, or record a working
  caption device through a relay.
- **SOLVED for this family, 2026-12-17: a USL caption encoder recorded through a
  relay.** The message number is key byte **12**, not 11 (byte 11 stays 0x02);
  even is the server's request, odd is our reply. Integers are big-endian.

  | Number | Message | Request body after the u32 request id |
  |---|---|---|
  | 00 / 01 | Announce | int64 clock, device name (rest of the message) |
  | 02 / 03 | Get New Lease | u32 lease seconds (3600 here) |
  | 04 / 05 | Get Status (keepalive) | nothing |
  | 06 / 07 | Set RPL Location | u32 playout id, URL, NUL |
  | 08 / 09 | Set Output Mode | u8: 0 = disabled (film stopped), 1 = enabled (captioned film playing). There is no other play state |
  | 0a / 0b | Update Timeline | u32 playout id, int64 position in frames, int64 rate numerator (24), int64 rate denominator (1), u32 extensions length (0). About every 20 s while playing |
  | 0c / 0d | Terminate Lease | nothing; the server sent it twice, then closed the connection, and the reader reconnected at once |

  Text in a **reply** carries a 4-byte BER length (`83 xx xx xx`). Announce reply:
  id, the server's clock echoed, name text, u8 status, message text. Every other
  reply: id, u8 status, message text. Status 0 = accepted; 0x0a was sent while the
  list was being fetched. The RPL and the timed text are plain XML over HTTP from
  the server, no login. The reply to Terminate Lease carried status 4.
  The server can also go silent without closing the connection (it did for six
  minutes when the film was started), so a quiet link has to be dropped and redialed.
  The connector is built on this (D51) and ran a whole film on 2026-12-17. The raw
  recording is on the dev host in `~/.cache/oab-acsp/`, not in the repository.
  **Seen 2026-12-17:** pause, skip and resume (D54). A film with no caption track: the
  server connects and takes a lease, and sends no list, output mode or position at
  all, so it cannot be told from an idle server; phones get the welcome line.
  **Still to see:** two films in one playlist, a list with several
  reels (whether `TimelineOffset` counts frames), encrypted captions, and any other
  server family.

### B2. Phase 0B — browser local-appliance reality (real iOS/Android phones) [§13 Phase 0B, OPEN #13]
- **Needed:** iOS Safari + Android Chrome + desktop Chrome tested against the
  appliance for HTTP-vs-HTTPS, self-signed-cert warnings, mDNS `*.local` ICE
  candidate handling, captive-portal behavior, QR onboarding, autoplay gesture,
  Wake Lock, and host-only WebRTC connect.
- **Seam in code:** WebRTC signaling/transport is behind the media encode seam;
  secure-context strategy is configurable (D12). Patron page handles tap-to-start.
- **Clears:** primary audio path proof, secure-context decision (Phase 7), G3.
- **Workaround in place for QR onboarding (2026-08-21), which does NOT clear
  this blocker:** the appliance now renders a real per-show QR (`internal/qr`,
  DECISIONS D29), verified module-for-module against independent implementations
  and decoded by zxing-cpp — the ZXing engine many phone scanner apps are built
  on — including the actual PNGs the admin surface serves. That establishes the
  IMAGE is a valid QR carrying the right payload. It establishes nothing about a
  patron's phone: no iOS or Android camera, no lobby lighting, no printed card,
  no autofocus at arm's length, no cracked screen. §13 Phase 0B's "QR onboarding"
  scope item is unchanged and still needs real devices.
- **What the §6.7 build DID prove here (2026-08-20):** the appliance now really
  serves Opus over WebRTC. A Go subscriber speaking the same protocol as
  `assets/patron.js` joins the running three-process appliance, offers, applies
  the answer, and receives Opus RTP
  (`cmd/openaccessbridge-core/audio_e2e_test.go`). What it does NOT prove is
  anything phone-shaped: no iOS/Android browser, no venue AP, no mDNS candidate
  from a real browser, no autoplay-gesture behaviour, and — decisively — **no
  measurement of the phone-side jitter buffer**, which §6.7 names as the
  dominant term in the latency budget. Every one of those still needs B2.

### B3. Phase 0C — audio hardware + HI glass-to-ear latency (real ADCs/jacks/phones) [§13 Phase 0C, OPEN #7–10]
- **Needed:** mini-PC mic jacks, USB dongles/interfaces, TRS/TRRS adapters,
  RCA→3.5 wiring, attenuator pads, ground-loop isolators; real glass-to-ear
  latency measurement (wired vs Bluetooth) on a phone fleet.
- **Capture is written (D48, 2026-12-16).** Media opens real inputs, and was
  run on this host's on-board Line In (ALC1150). What stays blocked is
  everything that needs the kit: no USB dongle or interface, no input wider than
  two channels, and no unplugging of real hardware has been tried, and no
  latency from a real ADC has been measured.
- **Clears:** known-good hardware kit (§6.2), compatibility matrix (§11.3),
  gates G2a/G2b.
- **Now audible, which raises the stakes (2026-08-20):** the §6.7 path delivers
  this stand-in tone to a real subscriber, so the tone is no longer only a
  number on a dashboard — it is what a listener hears. The stand-in is therefore
  declared on the PATRON surface as well as the admin one
  (`PatronStream.test_tone` → "You are hearing a test tone, not this
  auditorium's audio"), and the synthetic source is paced at 1x
  (`capture.SyntheticTone.Realtime`) so what is delivered is 10 ms of audio per
  10 ms of clock rather than a generator running at whatever speed the CPU
  allows.
- **What the §11.4 latency pass did and did NOT clear (2026-08-20).** Cleared in
  software: the appliance-side contributors are measured as distributions rather
  than quoted from §6.7's table — channel map, level analysis, Opus encode
  transit, WebRTC fan-out transit, and an end-to-end appliance floor, plus a
  measured Opus pre-skip of 120 samples (2.5 ms) read off the RTP clock. Still
  gated by B3, and unchanged: **§11.4's actual deliverable, glass-to-ear
  latency**, which needs a known marker injected into a real ANALOG input and
  the phone's headphone output captured back — a loopback mic or splitter, real
  ADCs, and representative phones under good and degraded RF. Also still gated:
  §6.7 row 1 (analog capture + ALSA buffer, 5–20 ms), because there is no ADC
  here and the harness's 10 ms framing term is a synthetic frame size, not a
  real ALSA period; and §11.4's "continuous in-product latency estimate …
  calibrated against the loopback ground truth", which cannot be calibrated
  against a ground truth that does not exist yet. The dashboard therefore still
  reports `latency_measured:false`.

### B4. GStreamer dev libs + `webrtcbin` not installable (no passwordless apt) — **CLEARED IN SOFTWARE (D20)**
> **Status:** no longer blocking. The appliance-side WebRTC peer is now Pion
> (pure Go, no dev headers, no cgo) — see DECISIONS D20. GStreamer remains the
> Opus ENCODER via `gst-launch-1.0`, which needs only the runtime plugins that
> are present. The text below is kept because it still describes why the
> `webrtcbin` route was rejected.
- **Present:** GStreamer runtime 1.24.2 with `opusenc`, `audiotestsrc`,
  `alsasrc`, `level`.
- **Missing:** `gstreamer-1.0.pc` dev headers (so no go-gst cgo bindings) and the
  `webrtcbin` element (gst-plugins-bad / gst-plugins-rs).
- **Needed to clear:** `sudo apt install libgstreamer1.0-dev
  gstreamer1.0-plugins-bad gstreamer1.0-nice` (or the Rust webrtc plugin).
- **Workaround in place → now the shipped design:** the Opus encoder is a
  `gst-launch-1.0` subprocess per named stream, fed the mapped lane on stdin and
  emitting RTP on loopback UDP, which Pion fans out to the subscribers
  (`internal/audio/encode/stream.go`, `internal/audio/webrtcpeer`). No
  `webrtcbin`, no dev headers, no cgo.

### B5. nftables apply + sysctl forwarding toggle need root at runtime
- **Needed to clear:** the `openaccessbridge-firewall` helper runs as root (systemd
  unit) on the real appliance to apply rules and set `net.ipv4.ip_forward=0` /
  `net.ipv6.conf.all.forwarding=0`.
- **Workaround in place:** the firewall manager **generates and verifies** the
  ruleset and introspects forwarding/routes; `apply` is gated behind a dry-run
  mode when not root, and unit-tested by asserting generated rules, not by
  mutating this machine's live firewall.
- **Under Docker (D45, 2026-08-27):** the helper container carries exactly
  `NET_ADMIN`/`NET_RAW` plus `apparmor=unconfined` and `systempaths=unconfined`
  on the host network, and that set was MEASURED sufficient here for the
  forwarding-sysctl writes and the `nft` reads (by writing the host's current
  value back).
- **Largely cleared in software (D46, 2026-09-02).** The apply itself is no
  longer unexercised. `deploy/docker/netns-appliance-test.sh` (`make
  docker-posture`, and a CI job) runs the three processes in one container
  network namespace with two interfaces of its own and `--allow-apply`, where a
  real `nft -f` loads the ruleset, the five forwarding knobs really go to zero,
  `verify.Run` reads that kernel back (`firewall_active` AND
  `firewall_introspected`), the wizard completes over the green posture, the
  zones are proven separate by reaching the patron page on one interface and
  not the other, and §3.3's watchdog restores a flipped knob in 8 s and says so.
  A VM was not an option here: VT-x is disabled in this host's firmware
  (`kvm-ok`: no KVM extensions).
- **What B5 still gates:** the HOST namespace. The shipped appliance runs all
  three on the host's network with `deploy/docker/daemon.json` in force, and
  that arrangement, the systemd units, and real NICs remain unexercised. The
  gap is now "the host namespace and real hardware" rather than "the entire
  network posture".

### B6. Real cinema-server lab test (Phase 4, gate G1) and field pilot (Phase 9, G5)
- Hardware/venue/legal-gated by definition; out of scope. The caption path is
  validated against the simulator scenario suite instead (§11.1), which is the
  documented stand-in until lab time is available.

### B7. Real ST 429-5 MXF timed-text demux (asdcplib)
- **Present:** asdcplib source at `/home/libserv-2/asdcplib`.
- **Needed to clear:** build/link asdcplib (cgo) and replace the PROVISIONAL
  heuristic in `internal/caption/resolver/unwrap.go` with a proper Generic
  Container essence extractor. Only needed for servers that return MXF-wrapped
  track files (a Phase 0A finding, B1); servers returning plain XML don't hit it.
- **Workaround in place:** heuristic XML-essence extraction (DECISIONS D15),
  behind the same `Unwrap` seam.

### B8. No A/B partitions, no bootloader integration, no secure boot, no TPM [§9.4, §4.3 hardened tier]
- **Needed to clear:** an appliance IMAGE built with two system slots and a
  bootloader that honours a boot-target and attempt-count contract
  (grub-editenv, U-Boot's bootcount, or systemd-boot's counting), plus — for the
  hardened tier — secure boot and a TPM to hold the update-verification key.
  None of that is a software change to this repo; it is how the image and the
  hardware are built.
- **Seam in code:** `update.Platform` (`internal/update/slots.go`). This build
  ships `UnsupportedPlatform`, whose every method REFUSES with a reason naming
  what is missing. Nothing simulates a slot switch.
- **What IS built and tested here (2026-08-21):** the signed-bundle format and
  its verifier — trust store lookup by key id, signature over the exact manifest
  bytes, payload bound by digest and size, product and tier checks, and a refusal
  to downgrade or re-install unless an operator asks — and the complete A/B state
  machine: stage into the inactive slot, refuse to stage over an unproven image,
  count boot attempts BEFORE the boot, require the NEW image to confirm its own
  health, and roll back to the untouched known-good slot when it does not.
  An operator can verify a bundle from the update media on this appliance today
  and be told exactly what is wrong with it.
- **What that does NOT clear:** nothing can be installed and nothing can be
  rolled back on this image, and the operator surface says so as a field
  (`ab_supported: false`) rather than in prose that could be dropped. §9.4's
  promise — "a bad update never bricks a booth appliance" — is a promise about a
  machine that can boot the other slot, and this one cannot.
- **Key custody is also outstanding.** The appliance holds PUBLIC keys only and
  can never sign (asserted in `internal/invariants`), but the private half needs
  a custody story — an HSM or TPM, a rotation procedure, and a plan for what
  happens when a key is lost or leaked. That is a process question, not a code
  one, and it has not been answered.

### B9. Live-transcription (ASR) Phase 1 spike — target hardware, corpus, real HI, legal [DECISIONS D47, ACCEPTED IN PART]
- **Status:** D47 is accepted in part (2026-12-11): the product owner accepted
  the proposal and its defaults for OPEN items (a)–(d) and (f). Nothing is
  built. This blocker is what Phase 1 needs from outside this machine; Phase 1
  also waits on the two sign-offs below. Every latency, CPU and accuracy figure in
  `docs/research/live-transcription.md` was taken on this i7-5820K (CPU only,
  contended), and none is a word lag on target hardware. The Phase 1 harness
  (`spikes/asr/`) has since been run on the same host, reviewed, fixed and
  run again (`spikes/asr/BASELINE.md`, 111 runs): compute-included lag with
  p95 for every primary, licence-fallback and baseline candidate (Moonshine
  has no adapter; Kroko and NeMo-480 were not run), but to engine output only, against
  machine-drafted word timings nobody has checked, with synthetic non-speech
  — dev-host evidence,
  not evidence for or against D47's budget. It found that the primary
  candidate's punctuation model rewrites text already shown (display-stable
  p95 3.14 s in continuous running, over the proposed 2.5 s), so a punctuation
  freeze policy was needed before Phase 1 could judge it. Freeze policies were
  then measured on the same host (2026-12-11, `spikes/asr/BASELINE.md`): the
  append-only `freeze-append` brings that p95 to 1.25–1.43 s with nothing
  rewritten [M, dev host, unverified refs]. **The freeze policy is selected:**
  on 2026-12-11 the owner adopted `freeze-append` for the Phase 1 N100 run,
  accepting its reduced punctuation — harness presets
  `zipformer-en-int8+punct-phase1` (M=1 L=8 H=0.8 s, primary) and
  `zipformer-en-int8+punct-phase1-fast` (M=0 L=8 H=0.8 s, fallback), both
  capitalising a segment's first word after a silence endpoint. Its
  punctuation quality is re-judged in Phase 1 on the licensed corpus, against
  human-verified punctuation and casing (D47 budget section). **The music gate
  is built and measured on the dev host, not decided** (2026-12-13,
  `spikes/asr/BASELINE.md` "Music gate"): on real score, effects and crowd
  recordings and synthetic dialogue-over-music mixes, the ungated primary
  already met criterion 5 by one word's margin (1 word in 645 s), so the
  gate's benefit is unmeasured there; a gate would use the `+gate-vad`
  preset (SV=0.5, PRE=0.6, POST=0.3, D=1.6), which held 0 reference words at
  0.025 core-s per audio-second and, at D=1.6, held that one false word
  [M, dev host, unverified refs]. POST and D were chosen post hoc on the
  same corpus, D=1.6 for that very word. None of that material is film
  audio or a real HI feed. Whether Phase 1 keeps a gate is the owner's call;
  the owner asked for the 1.6 s deadline and its commit, not for a gate to
  be adopted.
- **Needed — target hardware:** an Intel N100 mini-PC, idle except for the
  appliance, to run each shortlisted model beside 2× opusenc at 10 ms (D25),
  Pion SRTP fan-out to 100 clients (the D11 cap of Low-Cost Replacement, the
  worst case) and WebSocket fan-out, with media and asr sharing cores unpinned
  as they would on the appliance, including a 3 h run at ambient temperature.
  The Pion and WebSocket load generator is `cmd/patron-loadgen` (built
  2026-12-14). On the dev host it has held 100 audio + 100 caption clients,
  been refused once at the cap, survived a 100-patron join storm and carried
  a rehearsal of step 6, all with the generator on the appliance's own host
  [M, dev host, not the N100]. The harness checks each row against the
  generator's report after the run (`rescore.py --load-report`), and both
  under-load rows of the rehearsal come out held. On the N100 it runs on a
  separate machine on the patron network (`spikes/asr/README.md` step 6); mDNS candidates and a
  real network path are untried. Record `grep avx_vnni /proc/cpuinfo` and the
  memory configuration (channels, speed), because the N100's int8 speed
  relative to this host is unknown in both directions. **An N305 as well if
  Nemotron Speech Streaming EN is to be judged**: it measured 1.04 core-s per
  audio-second at RTF 0.43 on 2 threads here [M], which would not fit an N100
  beside media if the N100 is 2–2.5× slower [E]. A Pi 5 only if it is still a
  target.
- **Needed — the loopback rig for go criterion 3:** D10 is glass-to-ear and
  needs the §11.4 loopback rig, which waits on B3. Until it exists, Phase 1
  judges criterion 3 on a labelled proxy: the media process's `FramesDropped`
  and status before and after every run, and encoder-path delay.
- **Needed — a licensed test corpus:** film-like dialogue over music and effects,
  licensed for this use (never show content: §9.4), with human transcripts AND
  human-verified word end times AND human-verified punctuation and casing (on
  which Phase 1 re-judges the adopted punctuation freeze policy). The research used ASR output as its timing
  reference, and the choice of reference halved or doubled the answer, so a
  word-lag figure without a human reference means nothing. Also a non-speech
  reel (score, songs with lyrics marked, effects, crowd), a foreign-language
  clip, and an analog-input and level set (hum, low level, clipping).
- **Needed — real HI capture (B3):** the field question — does transcription of
  a real processor's HI output, through the shipped consumer ADC path, behave
  like the corpus — cannot be answered until B3 provides a real input. Media
  refused real capture devices when this was written (it opens them since D48)
  (`cmd/openaccessbridge-media/main.go:251-255`).
- **Needed — legal and licence review:** go criterion 6 needs a qualified
  review of every candidate's licence, including the Zipformer and the online
  punctuation model, which are Apache-2.0 per their model cards only (the
  punctuation model's training data was not reviewed, and neither archive has
  a publisher hash); the NVIDIA Open Model License
  (2025-10-24) before any Nemotron EN ship (automatic termination on guardrail
  bypass, Notice file, litigation termination, indemnity, export control); the
  NGC Terms of Use redistribution terms if NeMo-480 is ever wanted; the 28 CFR
  36.303 positioning (voluntary fallback, never advertised as captioning,
  behaviour when an authored track fails) inside the Phase 9 review; CRTC
  2026-98 and Ofcom's primary guidelines, which were never read.
- **Needed — owner decisions:** the Phase 1 accuracy pass rule (D47 OPEN
  item (e)) was set by the owner on 2026-12-14 — 95% word accuracy, all
  declared configurations judged, undecided is no-go, 40 films over three
  music levels, two guards (`docs/research/asr-accuracy-threshold.md`); its
  engineering detail (level bands, words per film, hashes, seed) is fixed with
  the corpus before the thread sweep;
  the brief owner's acceptance of D47's guardrail #1 reading. The defaults for
  OPEN items (a)–(d) and (f) were accepted on 2026-12-11.
- **Offered — a dev-host GPU (GTX 1080, Pascal sm_61, 8 GB), reference tooling
  only.** It can speed up drafting reference transcripts and word timings with
  larger fp32 models, and run a second forced alignment of the human-corrected
  text from a different model family (wav2vec2/MMS CTC) so the words where
  machine references disagree are the ones a person checks first. It is not
  evidence for any go criterion: the appliance is a CPU-only N100, and a
  GPU-made reference is still a draft until `tools/refs.py import`. Measured
  runs stay CPU-only with no GPU job alongside; the harness hides GPUs from the
  engine child and flags a CUDA build in the venv. Pascal needs the 580 driver
  branch (the last for Pascal; security updates only), CUDA ≤ 12.9 and PyTorch
  ≤ 2.14 cu126 wheels [P]. On this host the installed 580 DKMS module is signed
  with a machine-owner key that is not enrolled while Secure Boot is on, which
  is the likely reason `nvidia-smi` fails today [E]; enrolling it needs root.
- **Seam in code:** none yet. D47 Phase 2 builds the tap, the asr supervisor and
  the arbiter against a pure-Go fake engine so that everything except the model
  is testable in CI before this blocker clears. `spikes/asr/` is the
  reproducible Phase 1 harness. The fixes its review asked for are in, and
  the baseline was re-run with them: CPU counted to process exit and reported
  on speech items only; a reference refused, even with
  `--allow-unverified-refs`, unless it is bound to its audio by sha256 and
  valid, and counted as human-verified only with `tools/refs.py import`
  provenance; lyrics reported apart from criterion 5; the appliance's
  `FramesDropped` read from the media log (`--appliance-log`; no appliance
  ran under the baseline, and in the step 6 rehearsal of 2026-12-14 it
  parsed but read 0 lines, because media logs nothing in steady state, so
  its zero means "none logged"); and an allow-list
  `.gitignore`, with `run.py` refusing a corpus inside the repo. Still
  missing from the harness: a spin-free CPU figure (sherpa-onnx 2.0.4 exposes
  no spin control), a C engine child, and any confidence output (the Pion
  and WebSocket load generator is `cmd/patron-loadgen`, outside the harness;
  after the run, `rescore.py --load-report` checks each harness row against
  its report: the load held at 100 + 100 with no generator flag over the
  row and one report window past it, on the row's host; across two hosts
  the clock offset is assumed, not measured); criterion 3 remains a
  proxy. Phase 1 also needs a named music/audio-event gate that holds words back only when no speech is
  detected (music alone never drops words; D47). It is built in the spike's
  engine child and measured on the dev host (`spikes/asr/gate.sh`; status
  above); the material that would show its benefit (score at film levels,
  effects under dialogue, a real HI mix) is part of the licensed corpus and
  of B3. The punctuation
  freeze policy is built, measured on the dev host and selected (the two
  presets above; dev-host confirmation run: `spikes/asr/freeze.sh adopted`).
  The reference workflow does not yet verify punctuation and casing:
  `tools/refs.py` neither asks the person to check them nor counts them
  (`count_edits` compares lower-cased words, so a casing fix counts as no
  edit and a punctuation fix only as a changed word). That is Phase 1 work.
- **Clears:** D47's six Phase 1 go criteria, the engine choice, the hardware SKU
  (D47 OPEN item (c)), and whether the proposed word-lag budget (p50 ≤ 1.5 s,
  p95 ≤ 2.5 s) is reachable at all.

## None of the above block the in-scope software work

The caption path (parser → resolver → timing → state machine → fan-out → patron
page), the audio qualifier/mapper, the firewall rule generation + verification
logic, the admin/setup surfaces, and the deployment-profile configuration are all
buildable and testable in software now, behind the seams above.
