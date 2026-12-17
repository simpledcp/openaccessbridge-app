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
