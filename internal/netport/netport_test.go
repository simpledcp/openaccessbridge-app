package netport

import (
	"net"
	"testing"
)

func port(t *testing.T, name string, cidrs ...string) Port {
	t.Helper()
	p := Port{Name: name}
	for _, c := range cidrs {
		ip, n, err := net.ParseCIDR(c)
		if err != nil {
			t.Fatal(err)
		}
		p.Nets = append(p.Nets, &net.IPNet{IP: ip, Mask: n.Mask})
	}
	return p
}

func TestSharedNetwork(t *testing.T) {
	for _, c := range []struct {
		name string
		a, b Port
		want string
	}{
		{"separate", port(t, "a", "192.168.50.1/24"), port(t, "b", "192.168.1.1/24"), ""},
		{"same", port(t, "a", "192.168.1.1/24"), port(t, "b", "192.168.1.9/24"), "192.168.1.0/24"},
		{"one inside the other", port(t, "a", "10.1.2.3/24"), port(t, "b", "10.1.0.1/16"), "10.1.2.0/24"},
		{"link-local is on every port", port(t, "a", "fe80::1/64", "169.254.1.1/16"), port(t, "b", "fe80::2/64", "169.254.9.9/16"), ""},
		{"IPv6", port(t, "a", "fd00:1::1/64"), port(t, "b", "fd00:1::2/64"), "fd00:1::/64"},
		{"no addresses", port(t, "a"), port(t, "b", "10.0.0.1/8"), ""},
	} {
		got, shared := SharedNetwork(c.a, c.b)
		if got != c.want || shared != (c.want != "") {
			t.Errorf("%s: got %q %v, want %q", c.name, got, shared, c.want)
		}
	}
}

func TestIPv4SkipsWhatNobodyCanReach(t *testing.T) {
	if ip := port(t, "a", "fd00::1/64", "127.0.0.1/8", "192.168.50.1/24").IPv4(); ip.String() != "192.168.50.1" {
		t.Errorf("got %v", ip)
	}
	if ip := port(t, "a", "fd00::1/64").IPv4(); ip != nil {
		t.Errorf("an IPv6-only port has no IPv4 address, got %v", ip)
	}
}

func TestListLeavesOutLoopback(t *testing.T) {
	ports, err := List()
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := Find(ports, "lo"); ok {
		t.Error("loopback is not a port anybody can plug into")
	}
}

// The listener must be limited to its port by the kernel, not merely by address.
func TestListenIsLimitedToThePort(t *testing.T) {
	l, err := Listen("lo", net.IPv4(127, 0, 0, 1), 0)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	c, err := net.Dial("tcp4", l.Addr().String())
	if err != nil {
		t.Fatalf("not reachable through its own port: %v", err)
	}
	c.Close()

	if l, err := Listen("no-such-port", net.IPv4(127, 0, 0, 1), 0); err == nil {
		l.Close()
		t.Fatal("a missing port must refuse rather than listen everywhere")
	}
}
