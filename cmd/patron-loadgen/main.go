package main // usage and limits: doc.go

import (
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/coder/websocket"
	"github.com/pion/webrtc/v4"
)

// sessionCookie is the patron session cookie internal/web sets on a QR join.
const sessionCookie = "oab_session"

const userAgent = "patron-loadgen (OpenAccessBridge D47 load generator)"

func main() {
	os.Exit(realMain(os.Args[1:], os.Stderr))
}

func realMain(args []string, stderr io.Writer) int {
	cfg, err := parseConfig(args, stderr)
	if err != nil {
		if !errors.Is(err, flag.ErrHelp) {
			fmt.Fprintln(stderr, "patron-loadgen:", err)
		}
		return 2
	}
	if err := checkWritable(cfg.out); err != nil {
		fmt.Fprintln(stderr, "patron-loadgen:", err)
		return 1
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	rep, err := run(ctx, cfg, stderr)
	if err != nil {
		fmt.Fprintln(stderr, "patron-loadgen:", err)
		if errors.Is(err, errUsage) {
			return 2
		}
		return 1
	}
	if err := writeReport(cfg.out, rep); err != nil {
		fmt.Fprintln(stderr, "patron-loadgen: writing the report:", err)
		return 1
	}
	fmt.Fprintf(stderr, "report written to %s (end: %s)\n", cfg.out, rep.EndReason)
	return 0
}

// streamState is one named stream's shared state across its audio clients.
type streamState struct {
	name      string
	clients   int
	table     *fanTable
	receiving atomic.Int64
}

type runner struct {
	cfg      *config
	host     hostInfo
	sameHost bool
	stderr   io.Writer
	api      *webrtc.API
	httpc    *http.Client
	origin   string

	audio    []*audioClient
	caps     []*captionClient
	streams  map[string]*streamState
	capTable *capTable
	aAgg     *audioAgg
	cAgg     *captionAgg
	pages    *pageAgg
	pionLogs *pionLogCounter

	receiving  atomic.Int64 // audio clients receiving RTP now
	subscribed atomic.Int64 // caption clients subscribed now
	showEnded  atomic.Bool

	tmu       sync.Mutex
	phase     string
	started   time.Time
	holdStart time.Time

	// Owned by the sampler goroutine until it stops.
	steadyAt      time.Time
	minRecvHold   int64
	minSubHold    int64
	clientSeconds float64
	goroutinesMax int
	windows       []windowOut
	winCores      []float64
	flagged       map[string]bool
	startCost     costSample
}

// run validates the placement, drives the ramp and the hold, and returns the
// report. A non-nil error means nothing was started.
func run(ctx context.Context, cfg *config, stderr io.Writer) (*report, error) {
	r, err := newRunner(cfg, stderr)
	if err != nil {
		return nil, err
	}
	return r.execute(ctx), nil
}

// lockedWriter serialises the progress output: the sampler writes its lines while
// the main goroutine announces the run's stages.
type lockedWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (l *lockedWriter) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Write(p)
}

func newRunner(cfg *config, stderr io.Writer) (*runner, error) {
	r := &runner{
		cfg: cfg, stderr: &lockedWriter{w: stderr}, host: readHostInfo(),
		aAgg: newAudioAgg(), cAgg: newCaptionAgg(), pages: newPageAgg(), pionLogs: &pionLogCounter{n: counts{}},
		streams: map[string]*streamState{}, flagged: map[string]bool{},
		minRecvHold: -1, minSubHold: -1,
		origin: cfg.base.Scheme + "://" + cfg.base.Host,
	}
	same, err := sameHost(cfg.base.Hostname())
	if err != nil {
		return nil, fmt.Errorf("resolving the target host: %w", err)
	}
	r.sameHost = same
	if cfg.coreLog != "" && !same {
		return nil, usageErr("--core-log needs this tool on the appliance host: on another machine there is no shared clock, and two clocks of unknown sync are not offered as a delay")
	}
	if cfg.coreLog != "" {
		if _, err := os.Stat(cfg.coreLog); err != nil {
			return nil, usageErr("--core-log: %v", err)
		}
	}
	if same && cfg.webrtc > 0 && overlapsAppliance(cfg.udpMin, cfg.udpMax) {
		return nil, usageErr("--udp-ports %d-%d overlaps the appliance's media range %d-%d on its own host: the generator would take ports the appliance needs",
			cfg.udpMin, cfg.udpMax, appliancePortMin, appliancePortMax)
	}
	if cfg.iface != "" {
		if _, err := net.InterfaceByName(cfg.iface); err != nil {
			return nil, usageErr("--iface %q: %v", cfg.iface, err)
		}
	}
	if cfg.mdns == "auto" {
		// A phone is another device: from another machine, gather .local
		// names as it does. On the appliance host, multicast loops back
		// inside one kernel and would distort the result, so plain IPs.
		cfg.mdns = "gather"
		if same {
			cfg.mdns = "off"
		}
	}
	if cfg.webrtc > 0 {
		if r.api, err = newAPI(cfg, r.pionLogs); err != nil {
			return nil, fmt.Errorf("building the WebRTC client: %w", err)
		}
	}
	r.httpc = &http.Client{
		Timeout: dialTimeout,
		// The redirect is followed by hand (join), so the cookie and each
		// request are counted.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}

	assigned := assignFeeds(cfg.webrtc, cfg.feeds)
	for _, f := range cfg.feeds {
		st := &streamState{name: f.stream}
		st.table = &fanTable{receivers: func() int { return int(st.receiving.Load()) }}
		r.streams[f.stream] = st
	}
	for i, s := range assigned {
		st := r.streams[s]
		st.clients++
		r.audio = append(r.audio, &audioClient{r: r, idx: i, stream: s, st: st})
	}
	for i := 0; i < cfg.captions; i++ {
		cc := &captionClient{r: r, idx: i}
		if len(cfg.langs) > 0 {
			cc.lang = cfg.langs[i%len(cfg.langs)]
		}
		r.caps = append(r.caps, cc)
	}
	r.capTable = newCapTable(cfg.captions, func(i int, lang string, since time.Time) bool {
		return r.caps[i].covered(lang, since)
	})
	return r, nil
}

func (r *runner) setPhase(p string) {
	r.tmu.Lock()
	r.phase = p
	if p == "hold" {
		r.holdStart = time.Now()
	}
	r.tmu.Unlock()
}

func (r *runner) currentPhase() string {
	r.tmu.Lock()
	defer r.tmu.Unlock()
	return r.phase
}

func (r *runner) execute(ctx context.Context) *report {
	cfg := r.cfg
	r.started = time.Now()
	r.startCost = sampleCost()
	r.setPhase("ramp")
	r.banner()

	pctx, pcancel := context.WithCancel(context.Background())
	defer pcancel()
	samplerStop := make(chan struct{})
	samplerDone := make(chan struct{})
	windowEnd := make(chan chan struct{})
	go func() {
		defer close(samplerDone)
		r.sampler(samplerStop, windowEnd)
	}()

	n := cfg.webrtc
	if cfg.captions > n {
		n = cfg.captions
	}
	var wg sync.WaitGroup
	endReason := ""
ramp:
	for i := 0; i < n; i++ {
		if cfg.rampPerS > 0 {
			at := r.started.Add(time.Duration(float64(i) / cfg.rampPerS * float64(time.Second)))
			if d := time.Until(at); d > 0 {
				t := time.NewTimer(d)
				select {
				case <-ctx.Done():
					t.Stop()
					endReason = "signal"
					break ramp
				case <-t.C:
				}
			}
		}
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			r.patron(pctx, i)
		}(i)
	}
	allDone := make(chan struct{})
	go func() {
		wg.Wait()
		close(allDone)
	}()

	if endReason == "" {
		r.setPhase("hold")
		var hold <-chan time.Time
		if cfg.duration > 0 {
			t := time.NewTimer(cfg.duration)
			defer t.Stop()
			hold = t.C
		}
		select {
		case <-ctx.Done():
			endReason = "signal"
		case <-hold:
			endReason = "duration"
		case <-allDone:
			endReason = "all_patrons_finished"
		}
	}
	r.setPhase("stopping")
	// The last hold (or ramp) window closes HERE, on counts taken before any
	// client is cancelled, so the teardown's falling counts, wall time and CPU
	// never land in it. A harness row is judged by those windows' _min.
	ack := make(chan struct{})
	windowEnd <- ack
	<-ack
	fmt.Fprintf(r.stderr, "stopping (%s): closing clients\n", endReason)
	pcancel()
	select {
	case <-allDone:
	case <-time.After(15 * time.Second):
		fmt.Fprintln(r.stderr, "warning: some clients did not close within 15 s")
	}
	close(samplerStop)
	<-samplerDone
	return r.buildReport(endReason, time.Now())
}

func (r *runner) banner() {
	cfg := r.cfg
	join := "tokenless"
	if cfg.token {
		join = "token (redacted)"
	}
	fmt.Fprintf(r.stderr, "patron-loadgen: target %s (%s), %d audio, %d captions, ramp %g/s, hold %s\n",
		r.origin, join, cfg.webrtc, cfg.captions, cfg.rampPerS, holdText(cfg.duration))
	fmt.Fprintf(r.stderr, "generator: %s, cpus %s (%d of %d), GOMAXPROCS %d, same host as target: %t\n",
		r.host.cpuModel, r.host.allowedCPUs, r.host.allowedN, r.host.hostCPUs, r.host.gomaxprocs, r.sameHost)
	if r.sameHost {
		r.flagged["SAME_HOST"] = true
		if r.host.allowedN >= r.host.hostCPUs {
			r.flagged["UNPINNED_ON_APPLIANCE_HOST"] = true
			fmt.Fprintln(r.stderr, "warning: this generator shares the appliance's host and is not pinned: "+
				"its CPU competes with the appliance's. Pin both with taskset for a dev-host exercise; on the N100, run it on another machine.")
		}
	}
	if cfg.label != "" {
		fmt.Fprintf(r.stderr, "label: %s\n", cfg.label)
	}
}

func holdText(d time.Duration) string {
	if d == 0 {
		return "until SIGINT/SIGTERM"
	}
	return d.String()
}

// patron is one simulated phone: a QR join, then its audio and caption
// clients side by side.
func (r *runner) patron(ctx context.Context, i int) {
	var ac *audioClient
	var cc *captionClient
	if i < len(r.audio) {
		ac = r.audio[i]
	}
	if i < len(r.caps) {
		cc = r.caps[i]
	}
	cookie := ""
	location := "/accessibility"
	if r.cfg.joinURL != "" {
		ck, loc, status, err := r.join(ctx)
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			// The join error is never printed: a url.Error carries the URL,
			// and the URL carries the token.
			if ac != nil {
				r.aAgg.inc("attempted")
				r.aAgg.fail("join_http", status)
			}
			if cc != nil {
				r.cAgg.inc("attempted")
				r.cAgg.inc("join_http")
			}
			return
		}
		cookie, location = ck, loc
	}
	if r.cfg.fetchPage {
		if status, err := r.loadPage(ctx, location, cookie); err != nil {
			if ctx.Err() != nil {
				return
			}
			if ac != nil {
				r.aAgg.inc("attempted")
				r.aAgg.fail("page_http", status)
			}
			if cc != nil {
				r.cAgg.inc("attempted")
				r.cAgg.inc("page_http")
			}
			return
		}
	}
	var ended atomic.Bool
	var wg sync.WaitGroup
	if ac != nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ac.loop(ctx, cookie, &ended)
		}()
	}
	if cc != nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			cc.loop(ctx, cookie, &ended)
		}()
	}
	wg.Wait()
}

var errJoin = errors.New("join refused")

// join is the QR path every phone takes, once per patron: GET the join URL,
// expect 302 and the session cookie. It returns the redirect's target path,
// which never carries the token (servePatronPage strips t=).
func (r *runner) join(ctx context.Context) (cookie, location string, status int, err error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, r.cfg.joinURL, nil)
	if err != nil {
		return "", "", 0, err
	}
	req.Header.Set("User-Agent", userAgent)
	resp, err := r.httpc.Do(req)
	if err != nil {
		return "", "", 0, err
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusFound {
		return "", "", resp.StatusCode, errJoin
	}
	location = "/accessibility"
	if loc, lerr := resp.Location(); lerr == nil && loc.Path != "" && loc.Query().Get("t") == "" {
		location = loc.RequestURI()
	}
	for _, c := range resp.Cookies() {
		if c.Name == sessionCookie && c.Value != "" {
			return c.Value, location, resp.StatusCode, nil
		}
	}
	return "", "", resp.StatusCode, errJoin
}

// loadPage is what a phone's browser does after the redirect, once per patron:
// the page, its stylesheet and script, and, when the page drew a caption
// language selector, patron.js's GET of /api/caption/languages (authorised per
// session). A page that does not load ends the patron (status, errJoin); an
// asset that does not load is counted and the patron goes on.
func (r *runner) loadPage(ctx context.Context, path, cookie string) (int, error) {
	t0 := time.Now()
	status, body, err := r.pageGet(ctx, path, cookie, 1<<20)
	if err != nil || status != http.StatusOK {
		r.pages.add("page", status, err)
		if err == nil {
			err = errJoin
		}
		return status, err
	}
	r.pages.add("page", status, nil)
	for _, asset := range []string{"/static/patron.css", "/static/patron.js"} {
		st, _, aerr := r.pageGet(ctx, asset, cookie, 4<<20)
		r.pages.add("asset", st, aerr)
	}
	if bytes.Contains(body, []byte(`data-captions="1"`)) && bytes.Contains(body, []byte(`id="lang"`)) {
		st, _, lerr := r.pageGet(ctx, "/api/caption/languages", cookie, 1<<20)
		r.pages.add("languages", st, lerr)
	}
	r.pages.took(time.Since(t0))
	return status, nil
}

func (r *runner) pageGet(ctx context.Context, path, cookie string, limit int64) (int, []byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, r.origin+path, nil)
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("User-Agent", userAgent)
	if cookie != "" {
		req.Header.Set("Cookie", sessionCookie+"="+cookie)
	}
	resp, err := r.httpc.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, limit))
	return resp.StatusCode, body, err
}

// runSessions is patron.js's reconnect policy for a socket that CLOSED: back
// off from 500 ms, doubling to 8 s, reset whenever a socket opened (onopen).
// show_ended is terminal. For captions that is the whole story: at the cap the
// server closes 1013 and the page retries about once a second. For audio a
// refusal does not close the socket, and the page does not retry it
// (audioClient.afterRefusal), so audio reconnects only after a drop.
func (r *runner) runSessions(ctx context.Context, ended *atomic.Bool, onReconnect func(), session func() sessionResult) {
	backoff := 500 * time.Millisecond
	for {
		res := session()
		if res.terminal || ended.Load() || ctx.Err() != nil || !r.cfg.reconnect {
			return
		}
		if res.opened {
			backoff = 500 * time.Millisecond
		}
		backoff = min(backoff*2, 8*time.Second)
		wait := backoff
		if res.retryAfter > 0 {
			wait = res.retryAfter
		}
		t := time.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C:
		}
		if ended.Load() {
			return
		}
		onReconnect()
	}
}

func (r *runner) wsURL(path, query string) string {
	u := url.URL{Scheme: "ws", Host: r.cfg.base.Host, Path: path, RawQuery: query}
	if r.cfg.base.Scheme == "https" {
		u.Scheme = "wss"
	}
	return u.String()
}

// dialOptions are a browser's: the session cookie and an Origin (the patron
// sockets accept any origin, so it is sent only for fidelity).
func (r *runner) dialOptions(cookie string) *websocket.DialOptions {
	h := http.Header{}
	h.Set("Origin", r.origin)
	h.Set("User-Agent", userAgent)
	if cookie != "" {
		h.Set("Cookie", sessionCookie+"="+cookie)
	}
	return &websocket.DialOptions{HTTPHeader: h}
}

func httpStatus(resp *http.Response) int {
	if resp == nil {
		return 0
	}
	return resp.StatusCode
}

// --- sampling ---------------------------------------------------------------------

// periodAcc accumulates one window or one progress interval.
type periodAcc struct {
	kind            int
	start           time.Time
	phase           string
	cost            costSample
	pkts, lost      int64 // cumulative at start
	capMsgs         int64
	connMin, subMin int64
}

type periodResult struct {
	start, end         time.Time
	phase              string
	connMin, connEnd   int64
	subMin, subEnd     int64
	pkts, lost         int64
	capMsgs            int64
	gap, fan, capSprd  hist
	cores, rssMB       float64
	schedP99, schedMax float64
	udpRcvbuf          int64
}

func (r *runner) audioTotals() (pkts, lost int64) {
	for _, a := range r.audio {
		p, l := a.stats.totals()
		pkts += p
		lost += l
	}
	return pkts, lost
}

func (r *runner) openPeriod(kind int, now time.Time, phase string, cost costSample) *periodAcc {
	p := &periodAcc{kind: kind, start: now, phase: phase, cost: cost,
		connMin: r.receiving.Load(), subMin: r.subscribed.Load()}
	p.pkts, p.lost = r.audioTotals()
	p.capMsgs = r.cAgg.messages()
	return p
}

func (p *periodAcc) observe(conn, sub int64) {
	p.connMin = min(p.connMin, conn)
	p.subMin = min(p.subMin, sub)
}

func (r *runner) closePeriod(p *periodAcc, now time.Time, cost costSample) periodResult {
	res := periodResult{start: p.start, end: now, phase: p.phase,
		connMin: p.connMin, connEnd: r.receiving.Load(), subMin: p.subMin, subEnd: r.subscribed.Load()}
	pk, lo := r.audioTotals()
	res.pkts, res.lost = pk-p.pkts, lo-p.lost
	res.capMsgs = r.cAgg.messages() - p.capMsgs
	for _, a := range r.audio {
		g := a.stats.takeGaps(p.kind)
		res.gap.merge(&g)
	}
	for _, st := range r.streams {
		f := st.table.takeSpread(p.kind)
		res.fan.merge(&f)
	}
	c := r.capTable.takeSpread(p.kind)
	res.capSprd.merge(&c)
	res.cores = cores(p.cost, cost)
	res.rssMB = cost.maxRSSMB
	res.schedP99, res.schedMax = schedQuantiles(p.cost, cost)
	res.udpRcvbuf = cost.udpRcvbuf - p.cost.udpRcvbuf
	return res
}

// Thresholds above which this generator's own state makes a window's loss,
// gaps and spread impossible to pin on the appliance.
const (
	saturatedShare = 0.80
	schedLateS     = 0.005
)

func (r *runner) generatorFlags(res periodResult) []string {
	var f []string
	if res.cores > saturatedShare*float64(r.host.allowedN) {
		f = append(f, "GENERATOR_SATURATED")
	}
	if res.schedP99 > schedLateS {
		f = append(f, "GENERATOR_SCHED_LATE")
	}
	if res.udpRcvbuf > 0 {
		f = append(f, "UDP_RCVBUF_ERRORS")
	}
	return f
}

func (r *runner) sampler(stop <-chan struct{}, windowEnd <-chan chan struct{}) {
	tick := time.NewTicker(250 * time.Millisecond)
	defer tick.Stop()
	now := time.Now()
	cost := r.startCost
	phase := r.currentPhase()
	win := r.openPeriod(perWindow, now, phase, cost)
	prog := r.openPeriod(perProgress, now, phase, cost)
	last := now
	for {
		var ack chan struct{}
		select {
		case <-stop:
			now = time.Now()
			r.sweep(now, true)
			if win.phase != "stopping" {
				r.closeWindow(win, now, sampleCost())
			}
			return
		case now = <-tick.C:
		case ack = <-windowEnd:
			// execute has set "stopping" and cancels nothing until this is
			// acknowledged: these counts are the last of the hold.
			now = time.Now()
		}
		r.sweep(now, false)
		// The counts first, then the phase. execute sets the phase before it
		// cancels any client, so a phase still equal to the window's proves
		// these counts were taken before the teardown began; a sample whose
		// phase moved on is not folded into the window it closes.
		recv, sub := r.receiving.Load(), r.subscribed.Load()
		phase = r.currentPhase()
		if phase == win.phase || ack != nil {
			win.observe(recv, sub)
		}
		prog.observe(recv, sub)
		r.clientSeconds += float64(recv+sub) * now.Sub(last).Seconds()
		last = now
		if g := runtime.NumGoroutine(); g > r.goroutinesMax {
			r.goroutinesMax = g
		}
		if r.steadyAt.IsZero() && phase != "stopping" &&
			recv == int64(r.cfg.webrtc) && sub == int64(r.cfg.captions) {
			r.steadyAt = now
			fmt.Fprintf(r.stderr, "steady: %d audio receiving, %d captions subscribed at %s\n", recv, sub, utc(now))
		}
		if phase == "hold" && !r.steadyAt.IsZero() {
			if r.minRecvHold < 0 || recv < r.minRecvHold {
				r.minRecvHold = recv
			}
			if r.minSubHold < 0 || sub < r.minSubHold {
				r.minSubHold = sub
			}
		}
		if ack != nil || phase != win.phase || now.Sub(win.start) >= r.cfg.window {
			c := sampleCost()
			if win.phase != "stopping" {
				r.closeWindow(win, now, c)
			}
			win = r.openPeriod(perWindow, now, phase, c)
		}
		if ack != nil {
			close(ack)
		}
		if now.Sub(prog.start) >= r.cfg.progress {
			c := sampleCost()
			r.progressLine(r.closePeriod(prog, now, c))
			prog = r.openPeriod(perProgress, now, phase, c)
		}
	}
}

func (r *runner) sweep(now time.Time, force bool) {
	for _, st := range r.streams {
		st.table.sweep(now, force)
	}
	r.capTable.sweep(now, force)
}

func (r *runner) closeWindow(p *periodAcc, now time.Time, cost costSample) {
	res := r.closePeriod(p, now, cost)
	flags := r.generatorFlags(res)
	for _, f := range flags {
		r.flagged[f] = true
	}
	if flags == nil {
		flags = []string{}
	}
	r.winCores = append(r.winCores, res.cores)
	r.windows = append(r.windows, windowOut{
		StartUTC: utc(res.start), EndUTC: utc(res.end), Phase: res.phase,
		AudioConnectedMin: res.connMin, AudioConnectedEnd: res.connEnd,
		AudioPkts: res.pkts, AudioLost: res.lost,
		GapP99MS: ms(res.gap.quantileS(0.99)), GapMaxMS: ms(res.gap.maxS),
		FanoutSpreadP95MS:     ms(res.fan.quantileS(0.95)),
		CaptionsSubscribedMin: res.subMin, CaptionsSubscribedEnd: res.subEnd,
		CaptionMsgs:        res.capMsgs,
		CaptionSpreadP95MS: ms(res.capSprd.quantileS(0.95)),
		GenCPUCores:        round3(res.cores), GenRSSMB: res.rssMB,
		GenSchedP99MS: ms(res.schedP99), GenSchedMaxMS: ms(res.schedMax),
		UDPRcvbufErrors: res.udpRcvbuf, Flags: flags,
	})
}

func (r *runner) progressLine(res periodResult) {
	secs := res.end.Sub(res.start).Seconds()
	pps := 0.0
	if secs > 0 {
		pps = float64(res.pkts) / secs
	}
	lossPct := 0.0
	if res.pkts+res.lost > 0 {
		lossPct = 100 * float64(res.lost) / float64(res.pkts+res.lost)
	}
	r.aAgg.mu.Lock()
	aRefused := r.aAgg.c["refused_at_cap"]
	var aFailed int64
	for _, v := range r.aAgg.failed {
		aFailed += v
	}
	aReconn := r.aAgg.c["reconnects"]
	r.aAgg.mu.Unlock()
	r.cAgg.mu.Lock()
	cRefused := r.cAgg.c["refused_at_cap"]
	r.cAgg.mu.Unlock()
	var tags []string
	for _, f := range []string{"SAME_HOST", "UNPINNED_ON_APPLIANCE_HOST"} {
		if r.flagged[f] {
			tags = append(tags, f)
		}
	}
	tags = append(tags, r.generatorFlags(res)...)
	tagText := ""
	if len(tags) > 0 {
		tagText = " [" + strings.Join(tags, " ") + "]"
	}
	fmt.Fprintf(r.stderr,
		"t=%.0fs %s audio %d/%d (cap-refused %d, failed %d, reconn %d) %.0f pkt/s lost %.3f%% gap p99 %.1fms max %.0fms spread p95 %.1fms"+
			" | captions %d/%d (cap-refused %d) msgs %d spread p95 %.1fms"+
			" | gen %.2f cores of %d (cpus %s) rss %.0fMB sched p99 %.1fms%s\n",
		res.end.Sub(r.started).Seconds(), r.currentPhase(),
		res.connEnd, r.cfg.webrtc, aRefused, aFailed, aReconn, pps, lossPct,
		ms(res.gap.quantileS(0.99)), ms(res.gap.maxS), ms(res.fan.quantileS(0.95)),
		res.subEnd, r.cfg.captions, cRefused, res.capMsgs, ms(res.capSprd.quantileS(0.95)),
		res.cores, r.host.allowedN, r.host.allowedCPUs, res.rssMB, ms(res.schedP99), tagText)
}
