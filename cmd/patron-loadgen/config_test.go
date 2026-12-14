package main

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const testToken = "cb1.c2VjcmV0.c2ln"

func TestParseConfigAcceptsTheStep6CommandLine(t *testing.T) {
	dir := t.TempDir()
	joinFile := filepath.Join(dir, "join.url")
	if err := os.WriteFile(joinFile, []byte("http://192.168.1.15:18181/accessibility?t="+testToken+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	cfg, err := parseConfig([]string{"--join-url", "@" + joinFile, "--webrtc", "100", "--captions", "100",
		"--ramp-per-s", "5", "--duration", "0", "--feeds", "HI:50,AD:50", "--out", filepath.Join(dir, "r.json")}, &stderr)
	if err != nil {
		t.Fatal(err)
	}
	if cfg.base.String() != "http://192.168.1.15:18181" || !cfg.token {
		t.Errorf("base %s token %v", cfg.base, cfg.token)
	}
	if len(cfg.feeds) != 2 || cfg.feeds[1].stream != "VI-N" {
		t.Errorf("feeds = %+v: AD must be reported as its wire name VI-N", cfg.feeds)
	}
	if cfg.udpMin != 20001 || cfg.udpMax != 29999 || overlapsAppliance(cfg.udpMin, cfg.udpMax) {
		t.Errorf("the default ICE range %d-%d must sit outside the appliance's 10000-20000", cfg.udpMin, cfg.udpMax)
	}
	if stderr.Len() != 0 {
		t.Errorf("a 0600 join file drew a warning: %s", stderr.String())
	}
	// The defaults are a phone's: its SRTP order, mDNS names off the
	// appliance host, the page loaded, no re-offer after a refusal.
	if cfg.srtp != "libwebrtc" || cfg.mdns != "auto" || !cfg.fetchPage || cfg.audioRetryAtCap != 0 {
		t.Errorf("srtp %q mdns %q fetch_page %v retry %v", cfg.srtp, cfg.mdns, cfg.fetchPage, cfg.audioRetryAtCap)
	}
}

// The order of this client's SRTP list is what media ends up encrypting with,
// because this client is the DTLS server (see srtpOffers).
func TestSRTPNegotiatedFollowsTheDTLSServersOrder(t *testing.T) {
	cases := []struct {
		offer, setup, want string
	}{
		{"libwebrtc", "a=setup:active", "AES_CM_128_HMAC_SHA1_80"},
		{"pion", "a=setup:active", "AEAD_AES_256_GCM"},
		{"gcm128", "a=setup:active", "AEAD_AES_128_GCM"},
		// Were media ever the DTLS server, its own (pion's) order would win.
		{"libwebrtc", "a=setup:passive", "AEAD_AES_256_GCM"},
		{"libwebrtc", "", "unknown"},
	}
	for _, c := range cases {
		if got := srtpNegotiated(srtpOffers[c.offer], "v=0\r\n"+c.setup+"\r\n"); got != c.want {
			t.Errorf("%s with %q: %s, want %s", c.offer, c.setup, got, c.want)
		}
	}
}

// srtpNegotiated assumes media offers pion's default SRTP list. If the
// appliance ever sets its own, the derivation must be revisited.
func TestMediaSetsNoSRTPProfiles(t *testing.T) {
	dir := filepath.Join("..", "..", "internal", "audio", "webrtcpeer")
	files, err := filepath.Glob(filepath.Join(dir, "*.go"))
	if err != nil || len(files) == 0 {
		t.Fatalf("no sources in %s: %v", dir, err)
	}
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		if bytes.Contains(b, []byte("SetSRTPProtectionProfiles")) {
			t.Errorf("%s sets SRTP profiles: mediaSRTPProfiles and srtpNegotiated no longer describe media", f)
		}
	}
}

func TestParseConfigRefusals(t *testing.T) {
	out := []string{"--out", "/tmp/x.json"}
	join := "http://h:1/accessibility?t=" + testToken
	cases := []struct {
		name string
		args []string
	}{
		{"neither join nor target", out},
		{"both join and target", append([]string{"--join-url", join, "--target", "http://h:1"}, out...)},
		{"join without a token", append([]string{"--join-url", "http://h:1/accessibility"}, out...)},
		{"target with a token", append([]string{"--target", "http://h:1/?t=x"}, out...)},
		{"not http", append([]string{"--target", "ftp://h:1"}, out...)},
		{"no --out", []string{"--target", "http://h:1"}},
		{"nothing to do", append([]string{"--target", "http://h:1", "--webrtc", "0", "--captions", "0"}, out...)},
		{"negative clients", append([]string{"--target", "http://h:1", "--webrtc", "-1"}, out...)},
		{"unknown feed", append([]string{"--target", "http://h:1", "--feeds", "VI-D"}, out...)},
		{"zero-weight feeds", append([]string{"--target", "http://h:1", "--feeds", "HI:0"}, out...)},
		{"bad port range", append([]string{"--target", "http://h:1", "--udp-ports", "30000-20000"}, out...)},
		{"bad srtp", append([]string{"--target", "http://h:1", "--srtp", "null"}, out...)},
		{"bad mdns", append([]string{"--target", "http://h:1", "--mdns", "query"}, out...)},
		{"negative retry", append([]string{"--target", "http://h:1", "--audio-retry-at-cap", "-1s"}, out...)},
		{"bad window", append([]string{"--target", "http://h:1", "--window", "0s"}, out...)},
		{"stray argument", append([]string{"--target", "http://h:1", "extra"}, out...)},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			var stderr bytes.Buffer
			_, err := parseConfig(c.args, &stderr)
			if !errors.Is(err, errUsage) {
				t.Fatalf("err = %v, want a usage error", err)
			}
			if strings.Contains(err.Error()+stderr.String(), testToken) {
				t.Fatal("a usage error printed the token")
			}
		})
	}
}

// The token admits anyone to the show; a join file others can read is called
// out, though not refused.
func TestJoinFileReadableByOthersIsCalledOut(t *testing.T) {
	dir := t.TempDir()
	f := filepath.Join(dir, "join.url")
	if err := os.WriteFile(f, []byte("http://h:1/accessibility?t="+testToken), 0o644); err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	if _, err := parseConfig([]string{"--join-url", "@" + f, "--out", filepath.Join(dir, "r.json")}, &stderr); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(stderr.String(), "readable by group or others") || strings.Contains(stderr.String(), testToken) {
		t.Errorf("warning = %q", stderr.String())
	}
}

// On the appliance's own host the generator must not compete for the
// appliance's media ports, and --core-log is refused off that host.
func TestPlacementRefusals(t *testing.T) {
	out := filepath.Join(t.TempDir(), "r.json")
	cfg, err := parseConfig([]string{"--target", "http://127.0.0.1:1", "--udp-ports", "15000-25000", "--out", out}, &bytes.Buffer{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := newRunner(cfg, &bytes.Buffer{}); !errors.Is(err, errUsage) {
		t.Errorf("an overlapping ICE range on the appliance host: err = %v, want a usage error", err)
	}
	cfg, err = parseConfig([]string{"--target", "http://192.0.2.1:1", "--core-log", "/dev/null", "--out", out}, &bytes.Buffer{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := newRunner(cfg, &bytes.Buffer{}); !errors.Is(err, errUsage) {
		t.Errorf("--core-log for a remote appliance: err = %v, want a usage error", err)
	}
}

func TestRealMainExitCodes(t *testing.T) {
	if code := realMain([]string{"--bogus"}, &bytes.Buffer{}); code != 2 {
		t.Errorf("bad flag: exit %d, want 2", code)
	}
	if code := realMain([]string{"--target", "http://127.0.0.1:1", "--out", "/nonexistent-dir/r.json"}, &bytes.Buffer{}); code != 1 {
		t.Errorf("unwritable --out: exit %d, want 1", code)
	}
}

// The refusal copy internal/web sends today, bucket by bucket.
func TestClassifyRefusal(t *testing.T) {
	for s, want := range map[string]string{
		"Too many phones are listening in this auditorium right now. Please try again in a moment, or contact theater staff.": "refused_at_cap",
		"Hearing assistance audio is not currently available. Please contact theater staff.":                                  "refused_unavailable",
		"Audio description audio signal is too low. Please contact theater staff.":                                            "refused_unavailable",
		"Listening on your phone is not available in this auditorium right now. Please contact theater staff.":                "refused_unavailable",
		"Listening could not be started. Please contact theater staff.":                                                       "refused_failed",
		"Something new.": "refused_unclassified",
	} {
		if got := classifyRefusal(s); got != want {
			t.Errorf("%q -> %s, want %s", s, got, want)
		}
	}
}
