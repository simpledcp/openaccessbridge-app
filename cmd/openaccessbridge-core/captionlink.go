package main

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"strings"
	"sync/atomic"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/caption/acsp"
	"github.com/simpledcp/openaccessbridge/internal/caption/resolver"
	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/security/firewall"
)

// captionLinkPoll is how soon an address saved on the setup page takes effect.
const captionLinkPoll = 2 * time.Second

// runCaptionLink feeds the caption path from the cinema server saved on the setup
// page, and follows that setting while running: nobody has to restart anything.
// demo, when given, feeds it while no server is set up, and allows the welcome
// captions while the server plays nothing captioned.
func (s *supervisor) runCaptionLink(ctx context.Context, demo func(context.Context)) {
	tick := time.NewTicker(captionLinkPoll)
	defer tick.Stop()
	type source struct {
		addr       string
		initiation model.ACSPInitiation
	}
	var (
		current source
		stop    = func() {}
	)
	for first := true; ; first = false {
		aud, _ := auditoriumProfile(s.store)
		want := source{cinemaServerAddr(aud), aud.ACSPInitiation}
		if first || want != current {
			stop()
			if !first {
				s.machine.ResetForReconnect()
			}
			current = want
			run := demo
			if want.addr != "" {
				run = func(ctx context.Context) { s.followServer(ctx, want.addr, want.initiation, demo != nil) }
			}
			stop = startStoppable(ctx, run)
		}
		select {
		case <-ctx.Done():
			stop()
			return
		case <-tick.C:
		}
	}
}

// startStoppable runs fn and returns a function that ends it and waits for it, so
// two sources never feed the caption path at once.
func startStoppable(ctx context.Context, fn func(context.Context)) func() {
	if fn == nil {
		return func() {}
	}
	ctx, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() { defer close(done); fn(ctx) }()
	return func() { cancel(); <-done }
}

func (s *supervisor) followServer(ctx context.Context, addr string, initiation model.ACSPInitiation, welcomeAllowed bool) {
	host, _, _ := net.SplitHostPort(addr)
	s.captionHost.Store(&host)
	defer s.captionHost.Store(nil)
	observe := func(acsp.Request) {}
	if welcomeAllowed {
		w := newWelcome(s.hub, func() bool {
			st := s.machine.State()
			return st.RPLLoaded && len(st.AvailableLanguages) == 0
		}, func() bool { return s.machine.State().State == model.StatePaused })
		s.welcome.Store(w)
		defer s.welcome.Store(nil)
		defer startStoppable(ctx, w.run)()
		observe = w.observe
	}
	link, err := acsp.NewSupervisor(acsp.SupervisorOptions{
		Machine: s.machine, ServerAddr: addr, Initiation: initiation, Log: s.log,
		Connector: acsp.ConnectorFunc(func(ctx context.Context, addr string) (acsp.Transport, error) {
			if initiation == model.ServerInitiated {
				return nil, fmt.Errorf("a server that opens the connection itself is not supported yet")
			}
			t, err := acsp.TCPConnector{}.Connect(ctx, addr)
			if err != nil {
				return nil, err
			}
			return watched{t, observe}, nil
		}),
	})
	if err != nil {
		s.log.Error(logging.EvProcessUnhealthy, logging.Field("reason", "caption_link_not_started"))
		return
	}
	_ = link.Run(ctx)
}

// cinemaServerAddr is the saved server as host:port, empty while there is none.
func cinemaServerAddr(aud model.AuditoriumProfile) string {
	hosts := firewall.ParseAllowlist(aud.CinemaServerIP)
	if len(hosts) == 0 {
		return ""
	}
	port := aud.ACSPPort
	if port == 0 {
		port = firewall.DefaultACSPPort
	}
	return net.JoinHostPort(strings.TrimSpace(hosts[0]), fmt.Sprint(port))
}

// captionHTTPClient downloads caption lists and captions, and only from the cinema
// server: the addresses come from outside, and must not send this appliance to
// anything else on the network.
func captionHTTPClient(allowed *atomic.Pointer[string]) *http.Client {
	return &http.Client{Timeout: resolver.DefaultHTTPTimeout, Transport: onlyHost{
		allowed: allowed, next: &http.Transport{DialContext: (&net.Dialer{Timeout: 3 * time.Second}).DialContext},
	}}
}

type onlyHost struct {
	allowed *atomic.Pointer[string]
	next    http.RoundTripper
}

func (o onlyHost) RoundTrip(r *http.Request) (*http.Response, error) {
	if host := o.allowed.Load(); host == nil || r.URL.Hostname() != *host {
		return nil, fmt.Errorf("caption download refused: not the cinema server")
	}
	return o.next.RoundTrip(r)
}
