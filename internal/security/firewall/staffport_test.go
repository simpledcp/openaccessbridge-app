package firewall

import (
	"strings"
	"testing"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

func TestStaffPortRule(t *testing.T) {
	in := Inputs{
		Profile: model.ProfilePatronFacing, TheaterIface: "eth0", ClientIface: "eth1",
		Auditorium: model.AuditoriumProfile{CinemaServerIP: "10.10.20.15"}, StaffIfaces: []string{"eth2"},
	}
	rules, err := Generate(ConfigFromInputs(in))
	if err != nil {
		t.Fatal(err)
	}
	// iifname: an unplugged staff adapter must not make nft reject the ruleset.
	if !strings.Contains(rules, `iifname "eth2" tcp dport 8443 accept`) {
		t.Errorf("no staff rule in:\n%s", rules)
	}
	if strings.Count(rules, "8443") != 1 {
		t.Errorf("the admin port is admitted somewhere else too:\n%s", rules)
	}

	in.StaffIfaces = nil
	if rules, _ = Generate(ConfigFromInputs(in)); strings.Contains(rules, "8443") {
		t.Errorf("no staff port, so no admin port:\n%s", rules)
	}
	for _, bad := range []string{"eth0", "eth1", `x" accept`, ""} {
		in.StaffIfaces = []string{bad}
		if _, err := Generate(ConfigFromInputs(in)); err == nil {
			t.Errorf("staff port %q must be refused", bad)
		}
	}
}

func TestStaffOnThePatronPort(t *testing.T) {
	in := Inputs{
		Profile: model.ProfilePatronFacing, TheaterIface: "eth0", ClientIface: "eth1",
		Auditorium:  model.AuditoriumProfile{CinemaServerIP: "10.10.20.15"},
		StaffIfaces: []string{"eth1"}, StaffOnPatronPort: true,
	}
	rules, err := Generate(ConfigFromInputs(in))
	if err != nil || strings.Count(rules, "8443") != 1 || !strings.Contains(rules, `iifname "eth1" tcp dport 8443 accept`) {
		t.Errorf("%v:\n%s", err, rules)
	}
	in.StaffIfaces = []string{"eth0"}
	if _, err := Generate(ConfigFromInputs(in)); err == nil {
		t.Error("the theater port must be refused all the same")
	}
}

func TestOnePortForEverything(t *testing.T) {
	in := Inputs{
		Profile: model.ProfilePatronFacing, TheaterIface: "eth0", ClientIface: "eth0",
		Auditorium:  model.AuditoriumProfile{CinemaServerIP: "10.10.20.15"},
		StaffIfaces: []string{"eth0"}, StaffOnPatronPort: true,
	}
	if _, err := Generate(ConfigFromInputs(in)); err == nil {
		t.Fatal("one port without agreement must be refused")
	}
	in.OnePort = true
	rules, err := Generate(ConfigFromInputs(in))
	if err != nil {
		t.Fatal(err)
	}
	if _, forward, _ := strings.Cut(rules, "chain forward {"); strings.Contains(strings.Split(forward, "}")[0], " accept\n") {
		t.Errorf("sharing a port must not forward anything:\n%s", rules)
	}
	if strings.Count(rules, "policy drop") != 3 {
		t.Errorf("every chain still denies by default:\n%s", rules)
	}
}
