// Command openaccessbridge-core is the main supervised process (§3.5): the ACSP
// state machine, RPL/timed-text parsing, timing engine, caption fan-out, and the
// web/admin server. It connects to the media and firewall helpers over loopback,
// runs the security self-introspection, and assembles the dashboard readiness.
//
// It is also the supervisor: it pushes the stored auditorium input profile to the
// media helper, has the privileged helper apply and verify the firewall, and
// reports each process's liveness to the dashboard (§3.5, §9.3, §10.6).
package main

import (
	"context"
	"flag"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/buildinfo"
	"github.com/simpledcp/openaccessbridge/internal/caption"
	"github.com/simpledcp/openaccessbridge/internal/caption/acsp"
	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/caption/resolver"
	"github.com/simpledcp/openaccessbridge/internal/config"
	"github.com/simpledcp/openaccessbridge/internal/deploy"
	"github.com/simpledcp/openaccessbridge/internal/ipc"
	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/logging/debugcapture"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/readiness"
	"github.com/simpledcp/openaccessbridge/internal/security/support"
	"github.com/simpledcp/openaccessbridge/internal/sim"
	"github.com/simpledcp/openaccessbridge/internal/web"
)

func main() {
	var (
		configPath = flag.String("config", defaultConfigPath(), "SQLite config database path (configuration only — never content)")
		patronBind = flag.String("patron-bind", "0.0.0.0:8080", "patron web bind address")
		adminBind  = flag.String("admin-bind", "127.0.0.1:8090", "admin web bind address (isolated in production profiles)")
		staffIface = flag.String("staff-iface", "", "network port staff open the admin pages on until one is chosen on the setup page (empty: none)")
		auditorium = flag.String("auditorium", "Auditorium 1", "auditorium identity shown to patrons")
		socketDir  = flag.String("socket-dir", ipc.DefaultSocketDir(), "loopback socket directory for the media/firewall helpers")
		demo       = flag.Bool("demo", true, "run a self-advancing in-process ACSP demo (no real server) driving the caption path")
		showVer    = flag.Bool("version", false, "print version and exit")
	)
	flag.Parse()

	log := logging.New(logging.Options{Component: buildinfo.ComponentCore, JSON: true})
	if *showVer {
		os.Stdout.WriteString("openaccessbridge-core " + buildinfo.Version + "\n")
		return
	}
	log.Info(logging.EvProcessStarted, logging.Field("version", buildinfo.Version))

	store, err := config.OpenSQLite(*configPath)
	if err != nil {
		log.Error(logging.EvProcessUnhealthy, logging.Field("error", err.Error()))
		os.Exit(1)
	}
	defer store.Close()
	profile := activeProfile(store, log)
	deployed, _ := deploy.Resolve(profile)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// D11: the per-profile concurrent-client cap is enforced by the fan-out
	// backpressure, which means the cap has to reach the fan-out (§12 capacity).
	// §9.4's `caption.cue.visible_no_text`: a cue was shown, in this language, for
	// this long — never its words. It is the sanctioned trade the no-content rule
	// leaves open for debugging a "captions look wrong" report, and it had no
	// production caller, so the only way to investigate one was to capture the
	// text itself.
	cueVisibility := logging.NewCueVisibilityTracker(log, logging.CueVisibilityOptions{})
	hub := fanout.NewHub(fanout.Options{
		Auditorium: *auditorium, MaxClients: deployed.MaxConcurrentClients,
		OnCueVisibility: cueVisibility.Observe,
	})
	ctrl := caption.NewController(caption.Options{Hub: hub})
	ctrl.Start()
	defer ctrl.Close()

	// The caption path — warnings sink (§8.3), resolver, loader, controller and
	// ACSP machine — built by the one constructor the tests also use, over a
	// memory-backed fetcher (a real server / Phase 0A wire contract swaps in
	// behind the same Resolver/Transport seam).
	fetcher := &resolver.MemoryFetcher{Files: map[string][]byte{}}
	stack := newCaptionStack(store, log, hub, ctrl, fetcher, 8<<20)
	machine := stack.machine

	sup := &supervisor{
		store: store, log: log, profile: profile, deployed: deployed,
		patronBind: *patronBind, adminBind: *adminBind,
		media:        newMediaClient(socketPath(*socketDir, ipc.SocketMedia), log),
		firewall:     newFirewallClient(socketPath(*socketDir, ipc.SocketFirewall), log),
		captionStack: stack,
		// Buffered by one: the change signal is a nudge to reconcile, and a
		// nudge that arrives while a reconciliation is already running must not
		// block the manager's timer goroutine.
		supportChanged: make(chan struct{}, 1),
	}
	// §9.4 support sessions. Constructing the manager CLOSES anything the audit
	// trail still shows as open: support mode fails closed across a restart
	// (internal/security/support).
	clearLegacySupportFlag(store, log)
	// §9.4 debug capture: the sanctioned way to record caption text or audio for
	// a support case. The sink is the unit's tmpfs RuntimeDirectory, so anything
	// left behind dies with a reboot, and RequireTmpfs refuses to start a capture
	// anywhere that is not really tmpfs — a capture that quietly wrote content to
	// the persistent filesystem is the guardrail-#5 breach this whole feature is
	// bounded to avoid.
	sup.debugCapture = debugcapture.New(debugcapture.Options{
		Dir:          filepath.Join(*socketDir, "debug-capture"),
		RequireTmpfs: true,
		Log:          log,
	})
	go sup.debugCapture.Run(ctx, debugcapture.DefaultSweepInterval)
	defer sup.debugCapture.Close()

	sup.support = support.New(support.Options{
		Store:    store,
		Log:      log,
		Endpoint: func() support.Endpoint { return supportEndpoint(store) },
		OnChange: sup.signalSupportChange,
	})
	sup.staff = web.NewStaffPorts(web.StaffPortOptions{
		Store: store, Log: log, Default: *staffIface, OnChange: sup.signalSupportChange,
	})
	// Install-time verification and the firewall apply happen BEFORE the surfaces
	// come up, so the dashboard's first answer is a measurement rather than a
	// zero value (§9.3 "at install and periodically at runtime").
	sup.reconcile(ctx)
	go sup.loop(ctx)

	srv, err := web.NewServer(web.Config{
		Profile: profile, PatronBind: *patronBind, AdminBind: *adminBind,
		Auditorium: *auditorium, AuditoriumID: auditoriumID(store),
		// §9.4: the locked profiles require a per-show patron token; Lab and Booth
		// Diagnostic stay open. An unrecognised stored profile requires one too —
		// the gate fails closed (web.RequirePerShowToken).
		DefaultLanguage: "en", PerShowToken: web.RequirePerShowToken(profile),
	}, web.Deps{
		Hub: hub, Log: log, Store: store,
		Languages: func() []web.LangOption { return langOptions(machine.State().AvailableLanguages) },
		// The patron audio surface projects this down to availability only; no
		// device name, level or reason string reaches a patron (§7.2).
		Audio: sup.media.audio,
		// §6.7 signaling rides this process's own patron WebSocket and is
		// relayed to openaccessbridge-media, which holds the peers (D20). The
		// deployment profile's client cap travels with each offer so peer
		// admission enforces the same number the caption fan-out does (D11).
		Signaler: &mediaSignaler{media: sup.media, log: log, maxPeers: deployed.MaxConcurrentClients},
		Status:   sup.status,
		// §7.2/§8.5: the room name comes from the STORE, resolved per request, so
		// naming a room in the setup wizard takes effect without a restart. The
		// --auditorium flag is a development fallback only: the shipped unit does
		// not pass it, and an appliance that has not been named must not tell its
		// patrons a build-time default (every screen would claim the same room).
		AuditoriumName: func() string {
			if name, ok, _ := store.GetSetting(config.SettingAuditoriumName); ok {
				if trimmed := strings.TrimSpace(name); trimmed != "" {
					return trimmed
				}
			}
			if flagSet("auditorium") {
				return *auditorium
			}
			return ""
		},
		// §9.4: the surface that opens a way into this appliance, and the trail
		// that makes its use reviewable.
		Support:      sup.support,
		DebugCapture: sup.debugCapture,
		StaffPorts:   sup.staff,
		SupportTrail: store.RecentSupportSessions,
		// §9.4: verify-only on this image (no A/B slots, BLOCKERS B8).
		Update: newUpdateService(store, log),
		// The §6.4 calibration wizard reaches openaccessbridge-media over the SAME
		// loopback socket dir this process was given. Without it the wizard falls
		// back to the default location and reports "the media process is not
		// answering" for every device whenever core runs with --socket-dir.
		MediaSocketDir: *socketDir,
	})
	if err != nil {
		log.Error(logging.EvProcessUnhealthy, logging.Field("error", err.Error()))
		os.Exit(1)
	}
	errCh := make(chan error, 2)
	srv.Start(errCh)
	log.Info(logging.EvStateTransition,
		logging.Field("phase", "serving"),
		logging.Field("patron_bind", *patronBind),
		logging.Field("admin_bind", *adminBind),
		logging.Field("profile", string(profile)),
		logging.Field("max_clients", deployed.MaxConcurrentClients))

	if complete, _, _ := store.GetSetting(config.SettingSetupComplete); complete != "true" {
		log.Info(logging.EvStateTransition, logging.Field("phase", "awaiting_first_boot_setup"))
	}

	if *demo {
		runACSPDemo(ctx, log, machine, fetcher)
	}

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	failed := false
	select {
	case <-sig:
	case err := <-errCh:
		log.Error(logging.EvProcessUnhealthy, logging.Field("error", err.Error()))
		failed = true
	}
	cancel()
	sctx, scancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer scancel()
	_ = srv.Shutdown(sctx)
	log.Info(logging.EvStateTransition, logging.Field("phase", "shutdown"))
	if failed {
		// A surface that could not be served is a failed start, and the
		// supervisor has to see it as one: the unit's Restart=on-failure does not
		// restart an exit status of 0, so a refused bind would otherwise leave
		// the appliance quietly down. The deferred closers are skipped; the
		// process is ending either way and the config store is WAL-consistent.
		os.Exit(1)
	}
}

// runACSPDemo drives the ACSP machine through the canonical sequence and then lets
// the timing engine self-advance, with periodic lease keepalives and a loop at
// show end — a realistic end-to-end caption demo with no real server.
func runACSPDemo(ctx context.Context, log *logging.Logger, m *acsp.Machine, fetcher *resolver.MemoryFetcher) {
	const showMS int64 = 60000
	fetcher.Files["tt_en.xml"] = sim.TimedText("en", []sim.CueSpec{
		{StartMS: 1000, EndMS: 4000, Text: "Welcome to OpenAccessBridge."},
		{StartMS: 6000, EndMS: 10000, Text: "Captions are served locally to your phone."},
		{StartMS: 12000, EndMS: 16000, Text: "[MUSIC PLAYING]"},
	})
	fetcher.Files["tt_es.xml"] = sim.TimedText("es-419", []sim.CueSpec{
		{StartMS: 1000, EndMS: 4000, Text: "Bienvenido a OpenAccessBridge."},
		{StartMS: 6000, EndMS: 10000, Text: "Los subtítulos se sirven localmente."},
		{StartMS: 12000, EndMS: 16000, Text: "[MÚSICA]"},
	})
	rplBytes := sim.RPL("1", []sim.ReelSpec{{Number: 1, DurationMS: showMS, Resources: []sim.ResSpec{
		{ID: "res-en", Type: "ClosedCaption", Language: "en", Locator: "tt_en.xml"},
		{ID: "res-es", Type: "ClosedCaption", Language: "es-419", Locator: "tt_es.xml"},
	}}})

	m.Connected()
	m.Handle(sim.Announce("demo-server", "Auditorium 1", ""))
	m.Handle(sim.GetNewLease(30000))
	m.Handle(sim.UpdateTimeline(0, "1", acsp.PlayPlaying))
	m.Handle(sim.SetRPLInline(rplBytes))
	m.Handle(sim.SetOutputMode(true))
	log.Info(logging.EvStateTransition, logging.Field("phase", "demo_acsp_playing"))

	go func() {
		tick := time.NewTicker(1 * time.Second)
		defer tick.Stop()
		var elapsed int64
		var sinceKeepalive int64
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				m.Tick()
				elapsed += 1000
				sinceKeepalive += 1000
				if sinceKeepalive >= 10000 { // lease keepalive at well under half-lease
					m.Handle(sim.Status(30000))
					sinceKeepalive = 0
				}
				if elapsed >= showMS { // loop the demo show
					elapsed = 0
					m.Handle(sim.UpdateTimeline(0, "1", acsp.PlayPlaying))
				}
			}
		}
	}()
}

// captionMachineOptions builds the ACSP machine's configuration from the stored
// auditorium profile and settings. The caller fills in Controller/Resolver/Loader.
//
// This is where the caption path stops being silent: OnWarning routes the §5.2
// conditions (lease near expiry, an asset the server would not serve) into the
// dashboard's warning set, OnState feeds the clearing rules, and
// ExpectedFingerprint arms the §8.5 wrong-room guard against the identity pinned
// for this auditorium. Without them the machine raises warnings nobody receives.
func captionMachineOptions(store *config.SQLiteStore, log *logging.Logger, aud model.AuditoriumProfile, w *readiness.CaptionWarnings) acsp.Options {
	return acsp.Options{
		Log:                log,
		PreferredLanguages: preferredLanguages(store),
		// Wrong-room guard (§8.5/§10.5): the identity pinned for this auditorium
		// at setup. Empty disables it — an unprovisioned appliance pins nothing.
		//
		// BOTH halves. The screen name was collected by the setup wizard, stored
		// in the §10.5 profile, and then never passed here: the machine
		// implemented the comparison, the simulator exercised it, and production
		// supplied only the fingerprint — which is the half a server may not even
		// announce (B1). So on a real install the guard an installer had just
		// configured did nothing, and §8.5's "warn loudly if the connected server
		// does not match" could not fire on the one field an operator can
		// actually fill in today.
		ExpectedFingerprint: aud.ExpectedServerFingerprint,
		ExpectedScreenName:  aud.ExpectedScreenName,
		// The configured family attributes §5.3's unresolved-locator observations
		// when the server declares none on announce, which B1 says is the case to
		// expect. Without it the appliance still counts unresolved forms — it just
		// cannot say which vendor emits them, which is the only part of the count
		// that turns into a handler.
		ServerFamily: aud.ServerFamily,
		WarnFraction: leaseWarnFraction(store, log),
		FetchTimeout: assetFetchTimeout(store, log),
		OnState:      w.Observe,
		OnWarning:    w.Raise,
	}
}

// newCaptionLoader builds the caption-asset loader together with the wiring that
// makes a content degradation visible: every timed-text parse degradation is
// raised into the dashboard's warning set, and every load reports what it found
// so a condition that has passed is retired on evidence (§5.3, §5.4).
//
// It is one constructor rather than three lines at the call site so the tests
// drive the SAME wiring the binary does. A hook assigned only in main() is a hook
// no test can notice going missing.
func newCaptionLoader(p *resolver.Pipeline, fetchAheadReels int, w *readiness.CaptionWarnings) *resolver.Loader {
	loader := resolver.NewLoader(p, fetchAheadReels)
	loader.OnParseWarning = func(pw resolver.ParseWarning) { w.Raise(parseDegradationWarning(pw)) }
	loader.OnLoadComplete = captionLoadOutcomeSink(w)
	return loader
}

// captionLoadOutcomeSink returns the hook that CLEARS the two content warnings
// when the load that just ran found nothing to justify them (§5.3).
//
// This is the clearing half of guardrail #7. A caption-content condition must
// stop being reported because a later load measured it gone, never because the
// link state happened to change shape: the conditions are raised part-way
// through loading a show, before the server has necessarily said which playout
// is on screen, so anything inferred from the link state at that moment files
// them under the wrong show and drops them unread.
func captionLoadOutcomeSink(w *readiness.CaptionWarnings) func(resolver.LoadOutcome) {
	return func(o resolver.LoadOutcome) {
		// Ordered after this load's own OnParseWarning calls, so a load that DID
		// find degradation never clears itself.
		if o.DegradedAssets == 0 {
			w.Clear(model.WarnCaptionParseDegraded)
		}
		// The machine raises the "did not serve every asset" warning from the same
		// load's result, after Load returns, so clearing here cannot erase it.
		if o.MissingAssets == 0 {
			w.Clear(model.WarnCaptionAssetUnavailable)
		}
	}
}

// parseDegradationWarning turns a timed-text parse degradation into a dashboard
// warning. It names the classes — never a cue, a locator or a title (§9.4).
func parseDegradationWarning(w resolver.ParseWarning) model.Warning {
	severity := model.SeverityWarning
	msg := "Caption assets for " + w.Language + " parsed with warnings (" + joinClasses(w.Classes) + ")"
	for _, c := range w.Classes {
		if c == "all_cues_before_start_time" {
			// A whole reel of captions vanished: that is not a nit.
			severity = model.SeverityCritical
			msg = "A caption asset for " + w.Language + " lost every cue when normalized to its start time — that reel will show no captions"
		}
	}
	return model.Warning{Code: model.WarnCaptionParseDegraded, Message: msg, Severity: severity}
}

func joinClasses(classes []string) string {
	out := ""
	for i, c := range classes {
		if i > 0 {
			out += ", "
		}
		out += c
	}
	return out
}

func langOptions(langs []string) []web.LangOption {
	out := make([]web.LangOption, 0, len(langs))
	for _, l := range langs {
		out = append(out, web.LangOption{Code: l, Label: l})
	}
	return out
}

// auditoriumID is the stable room id bound into per-show patron tokens (§8.5).
// Empty lets internal/web derive one from the displayed room name.
func auditoriumID(store *config.SQLiteStore) string {
	profiles, _ := store.ListAuditoriumProfiles()
	for _, p := range profiles {
		if p.AuditoriumID != "" {
			return p.AuditoriumID
		}
	}
	return ""
}

func preferredLanguages(store *config.SQLiteStore) []string {
	profiles, _ := store.ListAuditoriumProfiles()
	for _, p := range profiles {
		if len(p.PreferredLanguages) > 0 {
			return p.PreferredLanguages
		}
	}
	return nil
}

// auditoriumProfile returns the stored §10.5 profile this appliance runs. One
// appliance serves one auditorium, so the first stored profile is it; the second
// result is false when setup has not created one yet, in which case the
// wrong-room guard and the media configuration stay switched off rather than
// running against a guess.
func auditoriumProfile(store *config.SQLiteStore) (model.AuditoriumProfile, bool) {
	profiles, err := store.ListAuditoriumProfiles()
	if err != nil || len(profiles) == 0 {
		return model.AuditoriumProfile{}, false
	}
	return profiles[0], true
}

// activeProfile reads the configured deployment posture. An un-provisioned or
// unrecognized value resolves to the safe default (Booth Diagnostic, D13) rather
// than Lab — a fresh appliance must not come up in the most permissive posture
// of the four (§9.2, §12.2).
func activeProfile(store *config.SQLiteStore, log *logging.Logger) model.FirewallProfile {
	v, ok, _ := store.GetSetting(config.SettingActiveProfile)
	if !ok || v == "" {
		return deploy.DefaultProfile
	}
	p, known := deploy.Resolve(model.FirewallProfile(v))
	if !known {
		// A stored profile we do not recognize is a misconfiguration, not a
		// reason to guess: fall back to the safe default and say so loudly
		// (guardrail #7 — never degrade silently).
		log.Warn(logging.EvStateTransition,
			logging.Field("configured_profile", "unrecognized"),
			logging.Field("resolved_profile", string(p.Name)))
	}
	return p.Name
}

// leaseWarnFraction reads the §5.2 lease-warning fraction. Out-of-range or
// unparsable values fall back to the default LOUDLY rather than silently, since
// a mis-set value changes when the booth is told the lease is slipping.
func leaseWarnFraction(store *config.SQLiteStore, log *logging.Logger) float64 {
	raw, ok, _ := store.GetSetting(config.SettingLeaseWarnFraction)
	if !ok || raw == "" {
		return readiness.DefaultLeaseWarnFraction
	}
	f, err := strconv.ParseFloat(raw, 64)
	if err != nil || f <= 0 || f >= 1 {
		log.Warn(logging.EvStateTransition,
			logging.Field("setting", config.SettingLeaseWarnFraction),
			logging.Field("result", "out_of_range_default_used"))
		return readiness.DefaultLeaseWarnFraction
	}
	return f
}

// assetFetchTimeout reads the §5.2 per-fetch timeout. Zero leaves the machine's
// own default in force.
func assetFetchTimeout(store *config.SQLiteStore, log *logging.Logger) time.Duration {
	raw, ok, _ := store.GetSetting(config.SettingAssetFetchTimeoutMS)
	if !ok || raw == "" {
		return 0
	}
	ms, err := strconv.Atoi(raw)
	if err != nil || ms <= 0 {
		log.Warn(logging.EvStateTransition,
			logging.Field("setting", config.SettingAssetFetchTimeoutMS),
			logging.Field("result", "out_of_range_default_used"))
		return 0
	}
	return time.Duration(ms) * time.Millisecond
}

func settingOr(store *config.SQLiteStore, key, def string) string {
	if v, ok, _ := store.GetSetting(key); ok && v != "" {
		return v
	}
	return def
}

func socketPath(dir, name string) string { return dir + "/" + name }

func defaultConfigPath() string {
	if d := os.Getenv("OPENACCESSBRIDGE_CONFIG"); d != "" {
		return d
	}
	if d := os.Getenv("OPENACCESSBRIDGE_STATE_DIR"); d != "" {
		return d + "/config.db"
	}
	return "openaccessbridge-config.db"
}
