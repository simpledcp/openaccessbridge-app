package web

import (
	"bytes"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/config"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/netport"
)

// staffRig is an appliance with four network ports and a listener per staff port
// on loopback, standing in for the ports' own addresses.
type staffRig struct {
	t     *testing.T
	store config.Store
	staff *StaffPorts
	srv   *Server

	mu      sync.Mutex
	ports   []netport.Port
	addr    map[string]string
	changes int
}

func staffPort(name, cidr string) netport.Port {
	p := netport.Port{Name: name, Index: 1}
	if cidr != "" {
		ip, n, err := net.ParseCIDR(cidr)
		if err != nil {
			panic(err)
		}
		p.Nets = []*net.IPNet{{IP: ip, Mask: n.Mask}}
	}
	return p
}

func newStaffRig(t *testing.T) *staffRig {
	t.Helper()
	store, err := config.OpenSQLite(filepath.Join(t.TempDir(), "c.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { store.Close() })
	rig := &staffRig{t: t, store: store, addr: map[string]string{}, ports: []netport.Port{
		staffPort("eth0", "10.10.20.2/24"), staffPort("eth1", "192.168.1.1/24"),
		staffPort("eth2", "192.168.50.1/24"), staffPort("eth3", "192.168.60.1/24"),
	}}
	rig.staff = NewStaffPorts(StaffPortOptions{
		Store: store, Default: "eth2",
		OnChange: func() { rig.mu.Lock(); rig.changes++; rig.mu.Unlock() },
		Ports: func() ([]netport.Port, error) {
			rig.mu.Lock()
			defer rig.mu.Unlock()
			return append([]netport.Port(nil), rig.ports...), nil
		},
		Listen: func(name string, _ net.IP, _ int) (net.Listener, error) {
			l, err := net.Listen("tcp4", "127.0.0.1:0")
			if err == nil {
				rig.mu.Lock()
				rig.addr[name] = l.Addr().String()
				rig.mu.Unlock()
			}
			return l, err
		},
	})
	rig.srv, err = NewServer(Config{
		Profile: model.ProfilePatronFacing, PatronBind: "0.0.0.0:0", AdminBind: "127.0.0.1:0",
	}, Deps{Hub: fanout.NewHub(fanout.Options{}), Store: store, StaffPorts: rig.staff})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(rig.staff.Close)
	rig.staff.Reconcile()
	return rig
}

func (r *staffRig) setPort(p netport.Port) {
	r.mu.Lock()
	defer r.mu.Unlock()
	for i := range r.ports {
		if r.ports[i].Name == p.Name {
			r.ports[i] = p
		}
	}
}

func (r *staffRig) credential() {
	r.t.Helper()
	hash, err := config.HashPassword("booth-password")
	if err != nil {
		r.t.Fatal(err)
	}
	if err := r.store.PutAdminCredential(config.AdminCredential{Username: "booth", PWHash: hash}); err != nil {
		r.t.Fatal(err)
	}
}

// get opens the setup state through a staff port; 0 means nothing answered.
func (r *staffRig) do(port, method, path string, body any, password string) (int, string) {
	r.t.Helper()
	r.mu.Lock()
	addr := r.addr[port]
	r.mu.Unlock()
	b, _ := json.Marshal(body)
	req, _ := http.NewRequest(method, "http://"+addr+path, bytes.NewReader(b))
	if password != "" {
		req.SetBasicAuth("booth", password)
	}
	c := &http.Client{Transport: &http.Transport{DisableKeepAlives: true}, Timeout: 5 * time.Second}
	resp, err := c.Do(req)
	if err != nil {
		return 0, err.Error()
	}
	defer resp.Body.Close()
	out, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(out)
}

func (r *staffRig) reachable(port string) bool {
	code, _ := r.do(port, "GET", "/admin", nil, "booth-password")
	return code == http.StatusOK
}

func (r *staffRig) assign(via, theater, client, staff string) (int, string) {
	return r.do(via, "POST", "/api/admin/setup/network",
		map[string]string{"theaterIface": theater, "clientIface": client, "staffIface": staff}, "booth-password")
}

func TestStaffPortServesTheAdminPagesBehindThePassword(t *testing.T) {
	r := newStaffRig(t)
	st := r.staff.Status()
	if !st.Open || st.Interface != "eth2" || st.URL != "http://192.168.50.1:8443/admin" {
		t.Fatalf("the installer's staff port is open and says its address: %+v", st)
	}
	r.credential()
	if code, _ := r.do("eth2", "GET", "/admin", nil, ""); code != http.StatusUnauthorized {
		t.Errorf("no password: %d", code)
	}
	if code, _ := r.do("eth2", "GET", "/admin", nil, "wrong"); code != http.StatusUnauthorized {
		t.Errorf("wrong password: %d", code)
	}
	if !r.reachable("eth2") {
		t.Error("the right password opens the page")
	}
	if got := r.staff.FirewallInterfaces(); len(got) != 1 || got[0] != "eth2" {
		t.Errorf("the ruleset admits %v", got)
	}
}

// §8.4: never on the patrons' network. Each refusal has to say what to do.
func TestStaffPortRefusesThePatronAndTheaterNetworks(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	for _, c := range []struct{ name, theater, client, staff, want string }{
		{"the patron port", "eth0", "eth3", "eth3", "patron port"},
		{"the theater port", "eth3", "eth1", "eth3", "cinema server port"},
		{"a port that is not there", "eth0", "eth1", "eth9", "no network port called eth9"},
	} {
		if code, body := r.assign("eth2", c.theater, c.client, c.staff); code != http.StatusBadRequest || !strings.Contains(body, c.want) {
			t.Errorf("%s: %d %q", c.name, code, body)
		}
	}
	// Two sockets on one switch separate nothing, whatever the names say.
	r.setPort(staffPort("eth3", "192.168.1.77/24"))
	if code, body := r.assign("eth2", "eth0", "eth1", "eth3"); code != http.StatusBadRequest || !strings.Contains(body, "192.168.1.0/24") {
		t.Errorf("a staff port on the patron network: %d %q", code, body)
	}
	if v, _, _ := r.store.GetSetting(config.SettingClientInterface); v != "" {
		t.Errorf("a refused choice must store nothing, stored %q", v)
	}
}

func TestStaffPortClosesWhenItsCableMovesToThePatronNetwork(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	if code, body := r.assign("eth2", "eth0", "eth1", "eth2"); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	r.setPort(staffPort("eth2", "192.168.1.50/24"))
	r.staff.Reconcile()
	if r.reachable("eth2") {
		t.Fatal("the admin pages are on the patron network")
	}
	st := r.staff.Status()
	if st.Open || !strings.Contains(st.Problem, "patron port (eth1)") {
		t.Errorf("status %+v", st)
	}
	if got := r.staff.FirewallInterfaces(); len(got) != 0 {
		t.Errorf("the ruleset still admits %v", got)
	}
	// Plugged back where it belongs, it opens by itself.
	r.setPort(staffPort("eth2", "192.168.50.1/24"))
	r.staff.Reconcile()
	if !r.reachable("eth2") {
		t.Error("the staff port did not come back")
	}
}

// Nobody on site has a terminal, so a wrong choice must not end in a box that
// only a terminal can reach.
func TestMovingTheStaffPortLocksNobodyOut(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	if code, body := r.assign("eth2", "eth0", "eth1", "eth3"); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if st := r.staff.Status(); st.Interface != "eth3" || st.Previous != "eth2" {
		t.Fatalf("status %+v", st)
	}
	if !r.reachable("eth2") {
		t.Fatal("the old port closed before the new one was tried")
	}
	if got := r.staff.FirewallInterfaces(); len(got) != 2 {
		t.Errorf("the ruleset must admit both for now, got %v", got)
	}
	// A wrong password through the new port proves nothing.
	r.do("eth3", "GET", "/admin", nil, "wrong")
	if !r.reachable("eth2") {
		t.Fatal("a failed sign-in closed the old port")
	}
	if !r.reachable("eth3") {
		t.Fatal("the new port does not work")
	}
	if r.reachable("eth2") {
		t.Error("the old port stays open after the new one was used")
	}
	if got := r.staff.FirewallInterfaces(); len(got) != 1 || got[0] != "eth3" {
		t.Errorf("the ruleset admits %v", got)
	}
}

// Choosing again before the new port was ever used keeps the one known to work.
func TestASecondChangeKeepsTheLastWorkingPort(t *testing.T) {
	r := newStaffRig(t)
	r.ports = append(r.ports, staffPort("eth4", "192.168.70.1/24"))
	r.credential()
	r.assign("eth2", "eth0", "eth1", "eth3")
	r.assign("eth2", "eth0", "eth1", "eth4")
	if st := r.staff.Status(); st.Interface != "eth4" || st.Previous != "eth2" {
		t.Fatalf("status %+v", st)
	}
	r.assign("eth2", "eth0", "eth1", "eth2")
	if st := r.staff.Status(); st.Interface != "eth2" || st.Previous != "" || !st.Open {
		t.Fatalf("back to the first: %+v", st)
	}
}

func TestStaffCannotCutThemselvesOff(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	for name, c := range map[string][3]string{
		"turning it off from itself":           {"eth0", "eth1", ""},
		"giving the port in use to patrons":    {"eth0", "eth2", "eth3"},
		"giving the port in use to the server": {"eth2", "eth1", "eth3"},
	} {
		if code, body := r.assign("eth2", c[0], c[1], c[2]); code != http.StatusBadRequest || !strings.Contains(body, "You are connected through") {
			t.Errorf("%s: %d %q", name, code, body)
		}
	}
	// At the appliance itself it can be turned off, and that answer is kept.
	ts := httptest.NewServer(r.srv.AdminHandler())
	defer ts.Close()
	r.mu.Lock()
	r.addr["console"] = ts.Listener.Addr().String()
	r.mu.Unlock()
	if code, body := r.assign("console", "eth0", "eth1", ""); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if r.staff.Configured() != "" || r.reachable("eth2") {
		t.Error("turned off, it must not fall back to the installer's default")
	}
}

func TestStaffPortFollowsAnAddressChange(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	r.setPort(staffPort("eth2", ""))
	r.staff.Reconcile()
	if st := r.staff.Status(); st.Open || !strings.Contains(st.Problem, "no network address") {
		t.Fatalf("status %+v", st)
	}
	r.setPort(staffPort("eth2", "192.168.55.9/24"))
	r.staff.Reconcile()
	if st := r.staff.Status(); st.URL != "http://192.168.55.9:8443/admin" || !r.reachable("eth2") {
		t.Errorf("status %+v", st)
	}
}

func TestThePortListSaysWhichOneIsInUse(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	_, body := r.do("eth2", "GET", "/api/admin/setup/ports", nil, "booth-password")
	var got networkPorts
	if err := json.Unmarshal([]byte(body), &got); err != nil {
		t.Fatalf("%v: %s", err, body)
	}
	if got.Via != "eth2" || got.Staff != "eth2" || len(got.Ports) != 4 {
		t.Errorf("%+v", got)
	}
}

func TestWrongPasswordsHaveToWait(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	now := time.Now()
	r.srv.signIn.now = func() time.Time { return now }
	for i := 0; i < maxWrongPasswords; i++ {
		if code, _ := r.do("eth2", "GET", "/admin", nil, "wrong"); code != http.StatusUnauthorized {
			t.Fatalf("try %d: %d", i, code)
		}
	}
	if code, body := r.do("eth2", "GET", "/admin", nil, "booth-password"); code != http.StatusTooManyRequests || !strings.Contains(body, "wait") {
		t.Fatalf("%d %q", code, body)
	}
	// Somebody else is not affected.
	req := httptest.NewRequest("GET", "/admin", nil)
	req.RemoteAddr = "192.168.50.77:5000"
	req.SetBasicAuth("booth", "booth-password")
	w := httptest.NewRecorder()
	r.srv.AdminHandler().ServeHTTP(w, req)
	if w.Code != http.StatusOK {
		t.Errorf("another computer: %d", w.Code)
	}
	now = now.Add(wrongPasswordWait)
	if !r.reachable("eth2") {
		t.Error("the wait never ends")
	}
}

func TestABurstOfGuessesIsLimited(t *testing.T) {
	l := newSignInLimiter()
	r := httptest.NewRequest("GET", "/admin", nil)
	started := 0
	for i := 0; i < 500; i++ {
		if l.begin(r) {
			started++
		}
	}
	if started != maxChecksAtOnce {
		t.Fatalf("%d checks under way at once", started)
	}
	for i := 0; i < started; i++ {
		l.end(r, false)
	}
	if l.begin(r) {
		t.Error("the burst counted for nothing")
	}
}

// The browser attaches the saved password to a request any web page makes to the
// appliance, so a change has to come from the appliance's own page.
func TestAnotherWebsiteCannotChangeSettings(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	for origin, want := range map[string]int{
		"http://evil.example": http.StatusForbidden, "http://192.168.50.1:8443": http.StatusOK,
	} {
		req := httptest.NewRequest("POST", "http://192.168.50.1:8443/api/admin/setup/profile", strings.NewReader(`{"profile":"lab"}`))
		req.Header.Set("Origin", origin)
		req.SetBasicAuth("booth", "booth-password")
		w := httptest.NewRecorder()
		r.srv.AdminHandler().ServeHTTP(w, req)
		if w.Code != want {
			t.Errorf("from %s: %d, want %d", origin, w.Code, want)
		}
	}
}

func (r *staffRig) share(via, theater, client, staff string) (int, string) {
	return r.do(via, "POST", "/api/admin/setup/network", map[string]any{
		"theaterIface": theater, "clientIface": client, "staffIface": staff, "staffSharesPatronPort": true}, "booth-password")
}

// D52: a box with no port to spare. It has to be agreed to, and needs a password.
func TestStaffCanShareThePatronPortWhenAgreed(t *testing.T) {
	r := newStaffRig(t)
	if code, body := r.share("eth2", "eth0", "eth1", "eth1"); code != http.StatusBadRequest || !strings.Contains(body, "password in step 1") {
		t.Fatalf("shared without a password: %d %q", code, body)
	}
	r.credential()
	if code, body := r.assign("eth2", "eth0", "eth1", "eth1"); code != http.StatusBadRequest || !strings.Contains(body, "tick the box") {
		t.Fatalf("shared without agreement: %d %q", code, body)
	}
	if code, body := r.share("eth2", "eth1", "eth0", "eth1"); code != http.StatusBadRequest || !strings.Contains(body, "cinema server port") {
		t.Fatalf("the box must not allow the theater port: %d %q", code, body)
	}
	if code, body := r.share("eth2", "eth0", "eth1", "eth1"); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if code, _ := r.do("eth1", "GET", "/admin", nil, ""); code != http.StatusUnauthorized {
		t.Errorf("a patron's phone without the password: %d", code)
	}
	if !r.reachable("eth1") {
		t.Fatal("staff cannot get in on the shared port")
	}
	st := r.staff.Status()
	if !st.OnPatronPort || st.URL != "http://192.168.1.1:8443/admin" || st.Problem != "" || st.Previous != "" {
		t.Errorf("status %+v", st)
	}

	// Saving again from the shared port works, and so does moving off it: it stays
	// open until the new port is proven, then closes.
	if code, body := r.share("eth1", "eth0", "eth1", "eth1"); code != http.StatusOK {
		t.Fatalf("saving again: %d %s", code, body)
	}
	if code, body := r.assign("eth1", "eth0", "eth1", "eth3"); code != http.StatusOK {
		t.Fatalf("moving off: %d %s", code, body)
	}
	if !r.reachable("eth1") || !r.staff.Status().OnPatronPort {
		t.Fatal("the shared port closed before the new one was tried")
	}
	// A second thought before that must not lock anybody out either.
	if code, body := r.assign("eth1", "eth0", "eth1", "eth2"); code != http.StatusOK || !r.reachable("eth1") {
		t.Fatalf("second move: %d %s", code, body)
	}
	if !r.reachable("eth2") || r.reachable("eth1") || r.staff.Status().OnPatronPort {
		t.Fatal("the patrons' port still has the admin pages")
	}
	// The agreement ended with it.
	if code, _ := r.assign("eth2", "eth0", "eth1", "eth1"); code != http.StatusBadRequest {
		t.Errorf("shared again without asking: %d", code)
	}
}

// A two-port box set up over its patron port, with nothing typed on the box.
func TestTwoPortBoxIsSetUpOverThePortItWillShare(t *testing.T) {
	r := newStaffRig(t)
	r.staff.opts.Default = "eth1"
	r.staff.Reconcile()
	if code, body := r.do("eth1", "POST", "/api/admin/setup/credentials",
		map[string]string{"username": "booth", "password": "booth-password"}, ""); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if code, body := r.share("eth1", "eth0", "eth1", "eth1"); code != http.StatusOK || !r.reachable("eth1") {
		t.Fatalf("%d %s", code, body)
	}
	_, body := r.do("eth1", "GET", "/api/admin/setup/ports", nil, "booth-password")
	if !strings.Contains(body, `"shared":true`) {
		t.Errorf("the page is not told of the agreement: %s", body)
	}
}

func (r *staffRig) choose(via, theater, client, staff string, share, one bool) (int, string) {
	return r.do(via, "POST", "/api/admin/setup/network", map[string]any{"theaterIface": theater, "clientIface": client,
		"staffIface": staff, "staffSharesPatronPort": share, "onePort": one}, "booth-password")
}

// D53: a box with one port, set up through that port and by nobody but its owner.
func TestOnePortForEverythingWhenAgreed(t *testing.T) {
	r := newStaffRig(t)
	r.mu.Lock()
	r.ports = r.ports[:1]
	r.mu.Unlock()
	r.staff.opts.Default = "eth0"
	r.staff.Reconcile()
	if code, body := r.choose("eth0", "eth0", "eth0", "eth0", true, true); code != http.StatusBadRequest || !strings.Contains(body, "password in step 1") {
		t.Fatalf("without a password: %d %q", code, body)
	}
	r.credential()
	if code, body := r.choose("eth0", "eth0", "eth0", "eth0", true, false); code != http.StatusBadRequest || !strings.Contains(body, "tick the box") {
		t.Fatalf("without agreement: %d %q", code, body)
	}
	if code, body := r.choose("eth0", "eth0", "eth0", "eth0", true, true); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if st := r.staff.Status(); !r.reachable("eth0") || !st.OnPatronPort || st.OnTheaterPort || st.Problem != "" {
		t.Fatalf("status %+v", st)
	}
	if v, _, _ := r.store.GetSetting(config.SettingOnePort); v != "true" {
		t.Error("the agreement was not kept")
	}

	// A second adapter is plugged in later. Moving patrons and staff to it withdraws
	// the agreement, and the old port stays open until the new one is proven.
	r.mu.Lock()
	r.ports = append(r.ports, staffPort("eth1", "192.168.1.1/24"))
	r.mu.Unlock()
	if code, body := r.choose("eth0", "eth0", "eth1", "eth1", true, false); code != http.StatusOK {
		t.Fatalf("moving: %d %s", code, body)
	}
	if v, _, _ := r.store.GetSetting(config.SettingOnePort); v == "true" {
		t.Error("the agreement outlived the choice")
	}
	if !r.reachable("eth0") || !r.staff.Status().OnTheaterPort {
		t.Fatal("the old port closed before the new one was tried")
	}
	if !r.reachable("eth1") || r.reachable("eth0") || r.staff.Status().OnTheaterPort {
		t.Error("the admin pages stayed on the cinema server port")
	}
}

// A port waiting to be retired is closed at once when it becomes the patrons'.
func TestAPendingPortGivenToPatronsCloses(t *testing.T) {
	r := newStaffRig(t)
	r.credential()
	r.assign("eth2", "eth0", "eth1", "eth3")
	ts := httptest.NewServer(r.srv.AdminHandler())
	defer ts.Close()
	r.mu.Lock()
	r.addr["console"] = ts.Listener.Addr().String()
	r.mu.Unlock()
	if code, body := r.assign("console", "eth0", "eth2", "eth3"); code != http.StatusOK {
		t.Fatalf("%d %s", code, body)
	}
	if r.reachable("eth2") {
		t.Error("the admin pages are on the patrons' port and nobody agreed to it")
	}
}
