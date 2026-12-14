package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"net/url"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The appliance's own WebRTC media range (webrtcpeer.DefaultPortMin/Max). A
// generator on the appliance host must stay out of it, or it takes ports the
// appliance needs for the very clients it is simulating.
const (
	appliancePortMin = 10000
	appliancePortMax = 20000
)

// feedWeight is one entry of --feeds.
type feedWeight struct {
	stream string // wire name: HI | VI-N
	weight int
}

// config is the validated command line.
type config struct {
	base      *url.URL // scheme://host:port of the patron listener
	joinURL   string   // the QR's URL; empty for --target
	token     bool     // a per-show token is in use (never the token itself)
	webrtc    int
	feeds     []feedWeight
	captions  int
	langs     []string
	rampPerS  float64
	duration  time.Duration
	iface     string
	udpMin    uint16
	udpMax    uint16
	srtp      string
	mdns      string // auto | gather | off (auto is resolved in newRunner)
	fetchPage bool
	// audioRetryAtCap re-offers after an `unavailable` refusal (0 = never, as
	// patron.js: the page shows the refusal and waits for a tap).
	audioRetryAtCap time.Duration
	reconnect       bool
	progress        time.Duration
	window          time.Duration
	coreLog         string
	label           string
	out             string
}

// errUsage marks a command-line error (exit 2), as opposed to a setup failure.
var errUsage = errors.New("usage")

func usageErr(format string, args ...any) error {
	return fmt.Errorf("%w: %s", errUsage, fmt.Sprintf(format, args...))
}

// parseConfig parses and validates the command line. It never prints the token.
func parseConfig(args []string, stderr io.Writer) (*config, error) {
	fs := flag.NewFlagSet("patron-loadgen", flag.ContinueOnError)
	fs.SetOutput(stderr)
	joinURL := fs.String("join-url", "", "the show's QR URL http://HOST:PORT/accessibility?t=TOKEN, or @FILE to read it from a file (mode 0600)")
	target := fs.String("target", "", "http://HOST:PORT of a patron listener whose profile needs no token (lab, booth_diagnostic)")
	webrtcN := fs.Int("webrtc", 100, "number of WebRTC audio clients (0 = none)")
	feeds := fs.String("feeds", "HI", "audio stream mix by wire name with weights, e.g. HI or HI:50,VI-N:50 (AD is accepted for VI-N)")
	captions := fs.Int("captions", 100, "number of caption WebSocket clients (0 = none)")
	langs := fs.String("langs", "", "comma list of caption languages assigned round-robin (empty = server default)")
	ramp := fs.Float64("ramp-per-s", 5, "patron joins per second (0 = all at once)")
	duration := fs.Duration("duration", 10*time.Minute, "hold time after the last join attempt (0 = until SIGINT/SIGTERM)")
	iface := fs.String("iface", "", "this machine's ICE interface (empty = every up, non-loopback interface)")
	udpPorts := fs.String("udp-ports", "20001-29999", "this machine's ICE UDP port range")
	srtp := fs.String("srtp", "libwebrtc", "SRTP profiles this client offers, in its order: libwebrtc (a phone's: AES_CM_128_HMAC_SHA1_80 first), pion (AES-256-GCM first), gcm128, gcm256, aes128cm")
	mdns := fs.String("mdns", "auto", "host candidates as mDNS .local names like a phone's (gather) or plain IPs (off); auto = gather on another machine, off on the appliance host")
	fetchPage := fs.Bool("fetch-page", true, "after the QR redirect, load the patron page, patron.js, patron.css and (with captions) /api/caption/languages, as a phone does")
	retryAtCap := fs.Duration("audio-retry-at-cap", 0, "NOT phone behaviour: re-offer this long after an audio refusal (0 = never, as the patron page)")
	reconnect := fs.Bool("reconnect", true, "reconnect like the patron page does; false measures attrition instead")
	progress := fs.Duration("progress", 10*time.Second, "interval of the stderr progress line")
	window := fs.Duration("window", 60*time.Second, "width of the report's time-series windows")
	coreLog := fs.String("core-log", "", "core's JSON log, for caption delivery delay (only when this tool runs on the appliance host)")
	label := fs.String("label", "", "free text recorded verbatim in the report")
	out := fs.String("out", "", "path of the JSON report (required)")
	if err := fs.Parse(args); err != nil {
		return nil, fmt.Errorf("%w: %v", errUsage, err)
	}
	if fs.NArg() > 0 {
		return nil, usageErr("unexpected argument %q", fs.Arg(0))
	}

	c := &config{
		webrtc: *webrtcN, captions: *captions, rampPerS: *ramp, duration: *duration,
		iface: *iface, srtp: *srtp, mdns: *mdns, fetchPage: *fetchPage, audioRetryAtCap: *retryAtCap,
		reconnect: *reconnect, progress: *progress,
		window: *window, coreLog: *coreLog, label: *label, out: *out,
	}
	if (*joinURL == "") == (*target == "") {
		return nil, usageErr("give exactly one of --join-url and --target")
	}
	if *joinURL != "" {
		raw, err := readJoinURL(*joinURL, stderr)
		if err != nil {
			return nil, err
		}
		u, err := url.Parse(raw)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
			return nil, usageErr("--join-url is not an http(s) URL")
		}
		if u.Query().Get("t") == "" {
			return nil, usageErr("--join-url carries no t= token: use the join_url from POST /api/admin/session, or --target for a tokenless profile")
		}
		c.joinURL, c.token = raw, true
		c.base = &url.URL{Scheme: u.Scheme, Host: u.Host}
	} else {
		u, err := url.Parse(*target)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
			return nil, usageErr("--target is not an http(s)://HOST:PORT URL")
		}
		if u.Query().Get("t") != "" {
			return nil, usageErr("--target must not carry a token; use --join-url")
		}
		c.base = &url.URL{Scheme: u.Scheme, Host: u.Host}
	}
	if c.out == "" {
		return nil, usageErr("--out is required")
	}
	if c.webrtc < 0 || c.captions < 0 {
		return nil, usageErr("--webrtc and --captions must not be negative")
	}
	if c.webrtc == 0 && c.captions == 0 {
		return nil, usageErr("nothing to do: --webrtc and --captions are both 0")
	}
	if c.rampPerS < 0 {
		return nil, usageErr("--ramp-per-s must not be negative")
	}
	if c.duration < 0 {
		return nil, usageErr("--duration must not be negative")
	}
	if c.progress <= 0 || c.window <= 0 {
		return nil, usageErr("--progress and --window must be positive")
	}
	fw, err := parseFeeds(*feeds)
	if err != nil {
		return nil, err
	}
	c.feeds = fw
	for _, l := range strings.Split(*langs, ",") {
		if l = strings.TrimSpace(l); l != "" {
			c.langs = append(c.langs, l)
		}
	}
	if c.udpMin, c.udpMax, err = parsePortRange(*udpPorts); err != nil {
		return nil, err
	}
	if _, ok := srtpOffers[c.srtp]; !ok {
		return nil, usageErr("--srtp must be libwebrtc, pion, gcm128, gcm256 or aes128cm")
	}
	switch c.mdns {
	case "auto", "gather", "off":
	default:
		return nil, usageErr("--mdns must be auto, gather or off")
	}
	if c.audioRetryAtCap < 0 {
		return nil, usageErr("--audio-retry-at-cap must not be negative")
	}
	return c, nil
}

// readJoinURL resolves --join-url's @FILE form. The token is a credential for
// the whole show, so a file readable by others is called out (not refused:
// the operator may have good reason).
func readJoinURL(v string, stderr io.Writer) (string, error) {
	if !strings.HasPrefix(v, "@") {
		return v, nil
	}
	path := v[1:]
	st, err := os.Stat(path)
	if err != nil {
		return "", usageErr("--join-url file: %v", err)
	}
	if st.Mode().Perm()&0o077 != 0 {
		fmt.Fprintf(stderr, "warning: %s is readable by group or others (mode %v); the token in it admits anyone to the show\n", path, st.Mode().Perm())
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return "", usageErr("--join-url file: %v", err)
	}
	return strings.TrimSpace(string(b)), nil
}

// parseFeeds parses "HI" or "HI:50,VI-N:50". AD is the patron name of VI-N.
func parseFeeds(s string) ([]feedWeight, error) {
	byName := map[string]int{}
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		name, w, hasW := strings.Cut(part, ":")
		name = strings.ToUpper(strings.TrimSpace(name))
		if name == "AD" {
			name = "VI-N"
		}
		if name != "HI" && name != "VI-N" {
			return nil, usageErr("--feeds: unknown stream %q (HI, VI-N or AD)", name)
		}
		weight := 1
		if hasW {
			n, err := strconv.Atoi(strings.TrimSpace(w))
			if err != nil || n < 0 {
				return nil, usageErr("--feeds: bad weight in %q", part)
			}
			weight = n
		}
		byName[name] += weight
	}
	var out []feedWeight
	for _, name := range []string{"HI", "VI-N"} {
		if w, ok := byName[name]; ok && w > 0 {
			out = append(out, feedWeight{name, w})
		}
	}
	if len(out) == 0 {
		return nil, usageErr("--feeds names no stream with a positive weight")
	}
	return out, nil
}

// assignFeeds gives audio client i its stream, deterministically and spread
// evenly in proportion to the weights (smooth weighted round-robin), so any
// prefix of the clients is as close to the mix as integers allow.
func assignFeeds(n int, feeds []feedWeight) []string {
	total := 0
	for _, f := range feeds {
		total += f.weight
	}
	current := make([]int, len(feeds))
	out := make([]string, n)
	for i := 0; i < n; i++ {
		best := 0
		for j, f := range feeds {
			current[j] += f.weight
			if current[j] > current[best] {
				best = j
			}
		}
		current[best] -= total
		out[i] = feeds[best].stream
	}
	return out
}

func parsePortRange(s string) (uint16, uint16, error) {
	lo, hi, ok := strings.Cut(s, "-")
	a, err1 := strconv.ParseUint(strings.TrimSpace(lo), 10, 16)
	b, err2 := strconv.ParseUint(strings.TrimSpace(hi), 10, 16)
	if !ok || err1 != nil || err2 != nil || a == 0 || b < a {
		return 0, 0, usageErr("--udp-ports must be LOW-HIGH, e.g. 20001-29999")
	}
	return uint16(a), uint16(b), nil
}

// overlapsAppliance reports whether a port range shares any port with the
// appliance's media range.
func overlapsAppliance(lo, hi uint16) bool {
	return lo <= appliancePortMax && hi >= appliancePortMin
}

// feedCounts is the report's view of the mix actually assigned.
func feedCounts(assigned []string) map[string]int {
	m := map[string]int{}
	for _, s := range assigned {
		m[s]++
	}
	return m
}

func sortedKeys[V any](m map[string]V) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
