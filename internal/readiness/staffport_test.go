package readiness

import (
	"testing"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

// D52: sharing is warned about everywhere and blocks nothing, in a locked profile too.
func TestASharedStaffPortWarnsWithoutBlocking(t *testing.T) {
	st := Assemble(Inputs{Deploy: Deploy{Profile: model.ProfilePatronFacing, AdminOnPatronNet: model.TriYes,
		StaffPort: model.StaffPortStatus{Interface: "eth1", Open: true, OnPatronPort: true}}})
	found := false
	for _, w := range st.Warnings {
		if w.Code == model.WarnAdminOnPatronNet {
			found = true
			if w.Severity == model.SeverityCritical {
				t.Error("a critical warning would keep setup from finishing")
			}
		}
	}
	if !found {
		t.Error("no warning on the dashboard")
	}
	for _, c := range BuildChecklist(st, ChecklistFacts{}).Checks {
		if c.ID == "admin_not_on_patron_net" && (c.State != model.CheckFail || c.Blocking) {
			t.Errorf("pre-show check %+v", c)
		}
	}
}
