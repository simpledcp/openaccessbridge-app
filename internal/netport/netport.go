// Package netport answers two questions about this machine's network ports: which
// ones there are, in terms a person standing behind the rack can act on, and how
// to listen on exactly one of them (§8.4, D50).
package netport

import (
	"context"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
)

// Port is one network port as the setup page offers it.
type Port struct {
	Name string `json:"name"`
	// Connected reports a live link: a cable with something powered at the other
	// end, or a joined wireless network. Plugging a cable in and watching which
	// entry changes is how an installer tells two identical sockets apart.
	Connected bool `json:"connected"`
	Wireless  bool `json:"wireless"`
	// VPN reports a tunnel with an address. It is no socket, but a technician who
	// reaches the box through one can be served on it.
	VPN bool `json:"vpn"`
	// Addresses are the IPv4 addresses on the port, with their networks.
	Addresses []string `json:"addresses"`

	// Index is the kernel's number for this port. A USB adapter that is pulled
	// out and put back keeps its name and gets a new one.
	Index int          `json:"-"`
	Nets  []*net.IPNet `json:"-"`
}

// IPv4 is the port's first usable IPv4 address, or nil.
//
// IPv4 only: the appliance's default-deny ruleset admits no IPv6 neighbour
// discovery, so an IPv6 address would be shown and never answer.
func (p Port) IPv4() net.IP {
	for _, n := range p.Nets {
		if ip := n.IP.To4(); ip != nil && usable(ip) {
			return ip
		}
	}
	return nil
}

func usable(ip net.IP) bool {
	return ip != nil && !ip.IsLoopback() && !ip.IsUnspecified() && !ip.IsMulticast()
}

// sysClassNet is where the kernel describes each port.
const sysClassNet = "/sys/class/net"

// List returns the ports that could carry a network, by name.
//
// Software-only interfaces (container links) are left out when the machine has real
// ports: they are not sockets anybody can plug a cable into. A VLAN on a real port
// is kept, since it is how a box with two sockets is given a third network, and so
// is a VPN that is up.
func List() ([]Port, error) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return nil, fmt.Errorf("list network ports: %w", err)
	}
	var real, all []Port
	for _, i := range ifaces {
		if i.Flags&net.FlagLoopback != 0 {
			continue
		}
		dir := filepath.Join(sysClassNet, i.Name)
		if exists(filepath.Join(dir, "bridge")) {
			continue // never joined to anything: §9.3 treats a bridge as a fault
		}
		p := Port{Name: i.Name, Index: i.Index, Addresses: []string{}}
		p.Connected = i.Flags&net.FlagUp != 0 && carrier(dir)
		p.Wireless = exists(filepath.Join(dir, "wireless")) || exists(filepath.Join(dir, "phy80211"))
		addrs, _ := i.Addrs()
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok {
				p.Nets = append(p.Nets, n)
				if n.IP.To4() != nil {
					p.Addresses = append(p.Addresses, n.String())
				}
			}
		}
		p.VPN = i.Flags&net.FlagPointToPoint != 0 && i.Flags&net.FlagUp != 0 && p.IPv4() != nil
		all = append(all, p)
		if p.VPN || exists(filepath.Join(dir, "device")) || hasLower(dir) {
			real = append(real, p)
		}
	}
	if len(real) > 0 {
		all = real
	}
	sort.Slice(all, func(a, b int) bool { return all[a].Name < all[b].Name })
	return all, nil
}

// Find returns the named port from a list.
func Find(ports []Port, name string) (Port, bool) {
	for _, p := range ports {
		if p.Name == name {
			return p, true
		}
	}
	return Port{}, false
}

// SharedNetwork reports an address range two ports have in common. That means
// they are plugged into the same network, or into two that cannot be told apart
// by address, and either way one port does not separate what is on the other.
func SharedNetwork(a, b Port) (string, bool) {
	for _, x := range a.Nets {
		for _, y := range b.Nets {
			if !usable(x.IP) || !usable(y.IP) || x.IP.IsLinkLocalUnicast() || y.IP.IsLinkLocalUnicast() {
				continue
			}
			if x.Contains(y.IP) || y.Contains(x.IP) {
				return (&net.IPNet{IP: x.IP.Mask(x.Mask), Mask: x.Mask}).String(), true
			}
		}
	}
	return "", false
}

// Listen accepts TCP connections that ARRIVE ON the named port, and no others.
//
// Listening on the port's address is not enough. Linux answers for any of its
// addresses on every port, so a phone on the patron network that sent packets
// for the staff address to this machine would be let in. SO_BINDTODEVICE makes
// the kernel match the port the packet came in on, whatever the firewall says.
// It needs no privilege since Linux 5.7.
func Listen(name string, ip net.IP, tcpPort int) (net.Listener, error) {
	lc := net.ListenConfig{Control: func(_, _ string, c syscall.RawConn) error {
		var bindErr error
		if err := c.Control(func(fd uintptr) { bindErr = syscall.BindToDevice(int(fd), name) }); err != nil {
			return err
		}
		if bindErr != nil {
			return fmt.Errorf("limit the listener to %s: %w", name, bindErr)
		}
		return nil
	}}
	return lc.Listen(context.Background(), "tcp4", net.JoinHostPort(ip.String(), fmt.Sprint(tcpPort)))
}

func exists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

// hasLower reports an interface stacked on another, as a VLAN is.
func hasLower(dir string) bool {
	entries, _ := os.ReadDir(dir)
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), "lower_") {
			return true
		}
	}
	return false
}

// carrier reads the link state. Reading it fails while the port is down.
func carrier(dir string) bool {
	b, err := os.ReadFile(filepath.Join(dir, "carrier"))
	return err == nil && strings.TrimSpace(string(b)) == "1"
}
