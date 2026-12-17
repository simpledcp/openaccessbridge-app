package verify

import (
	"testing"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

// D53: an agreed single port is warned about; an unagreed one still blocks, and the
// agreement excuses nothing but the port itself.
func TestOnePortBlocksOnlyWithoutAgreement(t *testing.T) {
	for _, c := range []struct {
		theater, client string
		agreed          bool
		want            string
	}{
		{"eth0", "eth0", false, model.SeverityCritical},
		{"eth0", "eth0", true, model.SeverityWarning},
	} {
		rep := Run(Config{Profile: model.ProfilePatronFacing, TheaterIface: c.theater, ClientIface: c.client, OnePort: c.agreed})
		got := ""
		for _, w := range rep.Warnings {
			if w.Code == model.WarnSharedInterface {
				got = string(w.Severity)
			}
		}
		if got != string(c.want) {
			t.Errorf("agreed=%v: severity %q, want %q", c.agreed, got, c.want)
		}
		if rep.ZonesSeparated {
			t.Errorf("agreed=%v: one port is never reported as separated", c.agreed)
		}
	}
}
