package web

// The staff port (§8.4 "a separate wired admin port", D50): the admin pages on
// one network port of their own, so a laptop in the booth can open them while a
// phone on the patron network cannot.
//
// What keeps patrons out is the port, not the password. The kernel hands the
// listener only connections that arrived on that port (netport.Listen), the
// ruleset admits only that port (internal/security/firewall), and the listener
// closes when the port turns out to be on the patrons' or the theater's network.
//
// The exception is a box without a port to spare (D52). Somebody can agree, on the
// setup page, to put the admin pages on the patrons' port. The password is then the
// only boundary, so the pages do not open there until one exists. On a box with one
// port, that port is the cinema server's as well (D53).

import (
	"context"
	"errors"
	"net"
	"net/http"
	"strconv"
	"sync"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/config"
	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/netport"
	"github.com/simpledcp/openaccessbridge/internal/security/firewall"
)

// StaffPortOptions configures StaffPorts.
type StaffPortOptions struct {
	Store config.Store
	Log   *logging.Logger
	// Default is the port used until one is chosen on the setup page: whoever
	// builds the appliance sets it (--staff-iface), so the first visit to the
	// setup page needs no terminal either.
	Default string
	// TCPPort defaults to firewall.DefaultAdminPort, the one the ruleset admits.
	TCPPort int
	// OnChange is told when the set of open ports changed, so the ruleset can
	// follow at once. It must not block.
	OnChange func()

	// Ports and Listen are replaced in tests.
	Ports  func() ([]netport.Port, error)
	Listen func(name string, ip net.IP, tcpPort int) (net.Listener, error)
}

// StaffPorts opens and closes the staff listener as the configuration and the
// machine's ports change.
type StaffPorts struct {
	opts StaffPortOptions

	mu       sync.Mutex
	handler  http.Handler
	open     map[string]*staffListener
	admitted []string // what the ruleset may admit
	previous string
	status   model.StaffPortStatus
}

type staffListener struct {
	index int
	ip    net.IP
	ln    net.Listener
	srv   *http.Server
}

// NewStaffPorts builds the manager. Nothing is opened until NewServer has given
// it the admin pages and Reconcile runs.
func NewStaffPorts(o StaffPortOptions) *StaffPorts {
	if o.Log == nil {
		o.Log = logging.Nop()
	}
	if o.TCPPort == 0 {
		o.TCPPort = firewall.DefaultAdminPort
	}
	if o.Ports == nil {
		o.Ports = netport.List
	}
	if o.Listen == nil {
		o.Listen = netport.Listen
	}
	if o.OnChange == nil {
		o.OnChange = func() {}
	}
	return &StaffPorts{opts: o, open: map[string]*staffListener{}}
}

// Configured is the chosen staff port, or "" for none.
func (p *StaffPorts) Configured() string {
	v, ok, _ := p.opts.Store.GetSetting(config.SettingStaffInterface)
	switch {
	case !ok || v == "":
		return p.opts.Default
	case v == config.StaffInterfaceNone:
		return ""
	}
	return v
}

// Status is the last Reconcile's outcome.
func (p *StaffPorts) Status() model.StaffPortStatus {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.status
}

// FirewallInterfaces lists the ports the ruleset should admit staff on.
func (p *StaffPorts) FirewallInterfaces() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]string(nil), p.admitted...)
}

// refuseStaffPort says why a port may not carry the admin pages, or "". shared
// allows the patrons' own port.
func refuseStaffPort(ports []netport.Port, name, theater, client string, shared bool) string {
	switch {
	case name == theater && name != client:
		return name + " is the cinema server port. Staff need another one."
	case name == client && !shared:
		return name + " is the patron port. Choose another port for staff, or tick the box that lets staff and patrons share it."
	}
	p, ok := netport.Find(ports, name)
	if !ok {
		return "The appliance has no network port called " + name + ". If it is a plug-in adapter, check that it is plugged in."
	}
	for _, other := range []struct{ name, what string }{{client, "patron"}, {theater, "cinema server"}} {
		if other.name == name {
			continue
		}
		if q, ok := netport.Find(ports, other.name); ok {
			if shared, yes := netport.SharedNetwork(p, q); yes {
				return name + " and the " + other.what + " port (" + other.name + ") are both on the network " + shared +
					". Connect the staff port to a separate network with a different address range."
			}
		}
	}
	return ""
}

// Reconcile opens what should be open and closes everything else. It is called
// at start, on every posture pass and after a change on the setup page, so a
// cable moved to the wrong network closes the pages within one pass.
func (p *StaffPorts) Reconcile() {
	current := p.Configured()
	previous, _, _ := p.opts.Store.GetSetting(config.SettingStaffInterfacePrevious)
	theater, _, _ := p.opts.Store.GetSetting(config.SettingTheaterInterface)
	client, _, _ := p.opts.Store.GetSetting(config.SettingClientInterface)
	agreed, _, _ := p.opts.Store.GetSetting(config.SettingStaffOnPatronPort)
	hasPassword, _ := p.opts.Store.HasAnyAdminCredential()
	ports, listErr := p.opts.Ports()

	p.mu.Lock()
	defer p.mu.Unlock()
	st := model.StaffPortStatus{Interface: current}
	var admitted []string
	keep := map[string]bool{}
	consider := func(name string) (problem string) {
		if listErr != nil {
			return "The appliance could not read its own network ports: " + listErr.Error()
		}
		// The previous port may have another job only if it had that job while staff
		// used it, and it has to last until the new one is proven.
		checked := theater
		if name == previous && name == theater {
			checked, st.OnTheaterPort = "", name != client
		}
		if why := refuseStaffPort(ports, name, checked, client, agreed == "true" || name == previous); why != "" {
			return why
		}
		if name == client {
			if !hasPassword {
				return "Create the admin password first. Until then anybody on the patron network could create it."
			}
			st.OnPatronPort = true
		}
		port, _ := netport.Find(ports, name)
		admitted = append(admitted, name)
		ip := port.IPv4()
		if ip == nil {
			return name + " has no network address yet. Check its cable, and that it was given an address when the appliance was installed."
		}
		if err := p.ensureOpenLocked(name, port.Index, ip); err != nil {
			return "The staff pages could not be opened on " + name + ": " + err.Error()
		}
		keep[name] = p.open[name] != nil
		return ""
	}
	if current != "" {
		st.Problem = consider(current)
		if l := p.open[current]; keep[current] && l != nil {
			st.Open = true
			st.URL = "http://" + net.JoinHostPort(l.ip.String(), strconv.Itoa(p.opts.TCPPort)) + "/admin"
		}
	}
	if previous != "" && previous != current {
		if consider(previous) == "" {
			st.Previous = previous
		}
	}
	for name, l := range p.open {
		if !keep[name] {
			delete(p.open, name)
			l.close()
			p.opts.Log.Info(logging.EvStateTransition,
				logging.Field("phase", "staff_port_closed"), logging.Field("interface", name))
		}
	}
	if st.Problem != "" && st.Problem != p.status.Problem {
		p.opts.Log.Warn(logging.EvStateTransition,
			logging.Field("phase", "staff_port_not_open"), logging.Field("interface", current))
	}
	p.previous, p.admitted, p.status = previous, admitted, st
}

// ensureOpenLocked leaves an unchanged listener alone. A new address, or an
// adapter that was replugged and so has a new kernel index, needs a new one.
func (p *StaffPorts) ensureOpenLocked(name string, index int, ip net.IP) error {
	if p.handler == nil {
		return nil // NewServer has not run yet
	}
	if l := p.open[name]; l != nil {
		if l.index == index && l.ip.Equal(ip) {
			return nil
		}
		delete(p.open, name)
		l.close()
	}
	ln, err := p.opts.Listen(name, ip, p.opts.TCPPort)
	if err != nil {
		return err
	}
	next := p.handler
	l := &staffListener{index: index, ip: ip, ln: ln, srv: &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), staffPortKey{}, name)))
		}),
		ReadHeaderTimeout: 10 * time.Second,
	}}
	p.open[name] = l
	go func() {
		if err := l.srv.Serve(ln); !errors.Is(err, http.ErrServerClosed) && !errors.Is(err, net.ErrClosed) {
			// Forget it, so the next pass opens it again.
			p.mu.Lock()
			if p.open[name] == l {
				delete(p.open, name)
			}
			p.mu.Unlock()
		}
	}()
	p.opts.Log.Info(logging.EvStateTransition,
		logging.Field("phase", "staff_port_open"), logging.Field("interface", name))
	return nil
}

// close stops accepting at once and lets a reply already under way finish: the
// request that moved the port is usually one of them.
func (l *staffListener) close() {
	l.ln.Close()
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if l.srv.Shutdown(ctx) != nil {
			l.srv.Close()
		}
	}()
}

// Close closes every staff listener.
func (p *StaffPorts) Close() {
	p.mu.Lock()
	defer p.mu.Unlock()
	for name, l := range p.open {
		delete(p.open, name)
		l.close()
	}
}

type staffPortKey struct{}

// arrivedOn is the staff port a request came in through; "" is the appliance
// itself (its own screen, or a tunnel).
func arrivedOn(r *http.Request) string {
	name, _ := r.Context().Value(staffPortKey{}).(string)
	return name
}

// proven retires the previous port once somebody has got in through the new one.
func (p *StaffPorts) proven(r *http.Request) {
	via := arrivedOn(r)
	if p == nil || via == "" {
		return
	}
	p.mu.Lock()
	retire := p.previous != "" && via == p.status.Interface
	if retire {
		p.previous = ""
	}
	p.mu.Unlock()
	if !retire {
		return
	}
	if err := p.opts.Store.PutSetting(config.SettingStaffInterfacePrevious, ""); err != nil {
		return
	}
	p.Reconcile()
	p.opts.OnChange()
}

// portChoice is step 2 of the setup page.
type portChoice struct {
	theater, client string
	// staff nil leaves the staff port as it is and "" turns it off.
	staff *string
	// shared: staff may use the patrons' port (D52).
	shared bool
	// onePort is "true" when theater and client are one port by agreement (D53).
	onePort string
}

// Assign stores which port does which job. The error is written for the person at
// the page.
func (p *StaffPorts) Assign(r *http.Request, c portChoice) error {
	theater, client, shared := c.theater, c.client, c.shared
	old, via := p.Configured(), arrivedOn(r)
	oldClient, _, _ := p.opts.Store.GetSetting(config.SettingClientInterface)
	oldTheater, _, _ := p.opts.Store.GetSetting(config.SettingTheaterInterface)
	newJob := func(name string) bool {
		return name == theater && name != oldTheater || name == client && name != oldClient
	}
	want := old
	if c.staff != nil {
		want = *c.staff
	}
	if via != "" {
		// Whoever is here came in through a staff port, and has no other way in.
		switch {
		case newJob(via) && !(shared && want == via && via == client):
			return errors.New("You are connected through " + via + " right now, so giving it another job would cut you off. " +
				"Move the staff port first, open this page through the new port, then come back to " + via + ".")
		case want == "":
			return errors.New("You are connected through the staff port right now, so turning it off would lock you out.")
		}
	}
	if want != "" {
		ports, err := p.opts.Ports()
		if err != nil {
			return errors.New("The appliance could not read its own network ports: " + err.Error())
		}
		if why := refuseStaffPort(ports, want, theater, client, shared); why != "" {
			return errors.New(why)
		}
		if ok, _ := p.opts.Store.HasAnyAdminCredential(); want == client && !ok {
			return errors.New("Create the admin password in step 1 first. Until then anybody on the patron network could create it.")
		}
	}
	// Agreement is for this choice of ports. Choosing separate ones withdraws it.
	agreed := ""
	if shared && want != "" && want == client {
		agreed = "true"
	}
	// Keep the last port known to work until the new one is proven. If the current
	// one never was, that is still the one before it. A port that is given another
	// job now is not kept.
	previous, _, _ := p.opts.Store.GetSetting(config.SettingStaffInterfacePrevious)
	if previous == "" && want != old {
		previous = old
	}
	if want == "" || previous == want || newJob(previous) {
		previous = ""
	}
	if err := p.opts.Store.PutSetting(config.SettingStaffInterfacePrevious, previous); err != nil {
		return err
	}
	if want != old {
		stored := want
		if stored == "" {
			stored = config.StaffInterfaceNone
		}
		if err := p.opts.Store.PutSetting(config.SettingStaffInterface, stored); err != nil {
			return err
		}
	}
	if err := p.opts.Store.PutSetting(config.SettingStaffOnPatronPort, agreed); err != nil {
		return err
	}
	if err := p.opts.Store.PutSetting(config.SettingOnePort, c.onePort); err != nil {
		return err
	}
	if err := p.opts.Store.PutSetting(config.SettingTheaterInterface, theater); err != nil {
		return err
	}
	if err := p.opts.Store.PutSetting(config.SettingClientInterface, client); err != nil {
		return err
	}
	p.Reconcile()
	p.opts.OnChange()
	return nil
}

// networkPorts is what the setup page's three pickers are drawn from.
type networkPorts struct {
	Ports   []netport.Port `json:"ports"`
	Theater string         `json:"theater"`
	Client  string         `json:"client"`
	Staff   string         `json:"staff"`
	// Shared: staff were allowed onto the patrons' port (D52).
	Shared bool `json:"shared"`
	// OnePort: the cinema server and the patrons may share one (D53).
	OnePort bool `json:"one_port"`
	// Via is the port this very page was opened through, "" at the appliance.
	Via       string                `json:"via"`
	StaffPort model.StaffPortStatus `json:"staff_port"`
}

func (s *Server) handleNetworkPorts(w http.ResponseWriter, r *http.Request) {
	ports, err := s.deps.StaffPorts.opts.Ports()
	if err != nil {
		http.Error(w, "the appliance could not read its own network ports", http.StatusInternalServerError)
		return
	}
	out := networkPorts{
		Ports: ports, Staff: s.deps.StaffPorts.Configured(),
		Via: arrivedOn(r), StaffPort: s.deps.StaffPorts.Status(),
	}
	out.Theater, _, _ = s.deps.Store.GetSetting(config.SettingTheaterInterface)
	agreed, _, _ := s.deps.Store.GetSetting(config.SettingStaffOnPatronPort)
	out.Shared = agreed == "true"
	onePort, _, _ := s.deps.Store.GetSetting(config.SettingOnePort)
	out.OnePort = onePort == "true"
	out.Client, _, _ = s.deps.Store.GetSetting(config.SettingClientInterface)
	writeJSON(w, out)
}
