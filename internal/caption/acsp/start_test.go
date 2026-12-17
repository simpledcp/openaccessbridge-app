package acsp

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/caption"
	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/caption/resolver"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

// startRig plays a server without a play state at a phone. The film has a caption
// per second that is its own number, so what the phone shows is where it thinks the
// film is.
type startRig struct {
	t     *testing.T
	now   time.Time
	m     *Machine
	ctrl  *caption.Controller
	phone *fanout.Subscriber
}

func newStartRig(t *testing.T) *startRig {
	t.Helper()
	var tt strings.Builder
	tt.WriteString(`<?xml version="1.0"?><SubtitleReel xmlns="x"><Language>en</Language><EditRate>1000 1</EditRate><TimeCodeRate>1000</TimeCodeRate><SubtitleList><Font>`)
	tc := func(s int) string { return fmt.Sprintf("00:%02d:%02d:000", s/60, s%60) }
	for s := 0; s < 300; s++ {
		fmt.Fprintf(&tt, `<Subtitle TimeIn="%s" TimeOut="%s"><Text>%d</Text></Subtitle>`, tc(s), tc(s+1), s)
	}
	tt.WriteString(`</Font></SubtitleList></SubtitleReel>`)
	r := &startRig{t: t, now: time.Unix(1000, 0)}
	clock := func() time.Time { return r.now }
	hub := fanout.NewHub(fanout.Options{})
	r.ctrl = caption.NewController(caption.Options{Hub: hub, Clock: clock})
	res := resolver.NewPluggable(&resolver.MemoryFetcher{Files: map[string][]byte{"tt_en.xml": []byte(tt.String())}}, nil, nil)
	r.m = New(Options{Controller: r.ctrl, Resolver: res, Clock: clock,
		Loader: resolver.NewLoader(resolver.NewPipeline(res, resolver.NewCache(1<<20), nil), 0)})
	var err error
	if r.phone, err = hub.Subscribe("en"); err != nil {
		t.Fatal(err)
	}
	r.m.Handle(Request{Type: ReqGetNewLease, LeaseMS: 3600000})
	r.m.Handle(Request{Type: ReqSetRPLLocation, RPLInline: []byte(strings.Replace(string(rplDoc()), "60000", "300000", 1))})
	return r
}

func (r *startRig) wait(d time.Duration) {
	for end := r.now.Add(d); r.now.Before(end); {
		r.now = r.now.Add(10 * time.Millisecond)
		r.m.Tick()
		r.ctrl.Evaluate()
	}
}

func (r *startRig) output(on bool) {
	r.m.Handle(Request{Type: ReqSetOutputMode, OutputEnabled: BoolPtr(on), OutputIsTransport: true})
}

func (r *startRig) position(ms int64, on bool) {
	q := Request{Type: ReqUpdateTimeline, TimelineMS: ms, PlayoutID: "1", OutputIsTransport: true}
	if on {
		q.PlayState = PlayPlaying
	}
	r.m.Handle(q)
}

func (r *startRig) shows(when, text string, status model.PatronCaptionStatus) {
	r.t.Helper()
	got := r.phone.Peek()
	if got.Text != text || got.Status != string(status) {
		r.t.Errorf("%s: phone shows %q (%s), want %q (%s)", when, got.Text, got.Status, text, status)
	}
}

// The order and spacing of what a Christie server sent (D54).
func TestCaptionsWaitForThePictureToMove(t *testing.T) {
	const active = model.PatronCaptionActive
	t.Run("film start", func(t *testing.T) {
		r := newStartRig(t)
		r.output(false)
		r.position(0, false)
		r.shows("cued up", "", model.PatronCaptionWaiting)
		r.output(true)
		r.position(0, true)
		r.wait(190 * time.Millisecond)
		r.position(0, true) // the picture moves now
		r.wait(900 * time.Millisecond)
		r.shows("0.9 s in", "0", active)
		r.wait(200 * time.Millisecond)
		r.shows("1.1 s in", "1", active)
	})
	t.Run("resumed after a skip", func(t *testing.T) {
		r := newStartRig(t)
		r.output(true)
		r.position(164000, true)
		r.wait(2700 * time.Millisecond)
		r.shows("announced, not moving", "164", active)
		r.wait(350 * time.Millisecond)
		r.position(164350, true)
		r.output(true)
		r.position(164350, true)
		r.wait(600 * time.Millisecond)
		r.shows("0.95 s in", "164", active)
		r.wait(100 * time.Millisecond)
		r.shows("1.05 s in", "165", active)
	})
	t.Run("a server that says nothing more", func(t *testing.T) {
		r := newStartRig(t)
		r.output(true)
		r.position(50000, true)
		r.wait(3900 * time.Millisecond)
		r.shows("still waiting", "50", active)
		r.wait(200 * time.Millisecond)
		r.shows("gave up waiting", "54", active)
	})
	t.Run("cued somewhere else before it moves", func(t *testing.T) {
		r := newStartRig(t)
		r.output(true)
		r.position(50000, true)
		r.wait(time.Second)
		r.position(90000, true)
		r.wait(2 * time.Second)
		r.shows("at the new place", "90", active)
	})
	t.Run("a position that waited behind a download", func(t *testing.T) {
		r := newStartRig(t)
		r.output(true)
		r.m.Handle(Request{Type: ReqUpdateTimeline, TimelineMS: 50900, lagMS: 900, PlayoutID: "1",
			PlayState: PlayPlaying, OutputIsTransport: true})
		r.shows("at the start", "50", active)
	})
}

func TestCaptionsOffPartwayIsAPause(t *testing.T) {
	playing := func(t *testing.T) *startRig {
		r := newStartRig(t)
		r.output(true)
		r.position(0, true)
		r.wait(200 * time.Millisecond)
		r.position(0, true)
		r.wait(9500 * time.Millisecond)
		r.shows("playing", "9", model.PatronCaptionActive)
		return r
	}
	t.Run("pause and resume", func(t *testing.T) {
		r := playing(t)
		r.output(false)
		r.shows("paused", "", model.PatronCaptionPaused)
		r.wait(10 * time.Minute)
		r.shows("still paused", "", model.PatronCaptionPaused)
		if st := r.m.State().State; st != model.StatePaused {
			t.Errorf("state %s", st)
		}
		r.output(true)
		r.position(9500, true)
		r.wait(700 * time.Millisecond) // nothing more is sent, and the film moved at once
		r.shows("resumed", "10", model.PatronCaptionActive)
	})
	t.Run("moved while paused", func(t *testing.T) {
		r := playing(t)
		r.output(false)
		r.wait(3 * time.Second)
		r.position(120000, false)
		r.shows("moved", "", model.PatronCaptionPaused)
		r.output(true)
		r.shows("captions on before a position", "120", model.PatronCaptionPaused)
		r.position(120000, true)
		r.shows("resumed", "120", model.PatronCaptionActive)
	})
	t.Run("loaded partway", func(t *testing.T) {
		r := newStartRig(t)
		r.output(false)
		r.position(164000, false)
		r.shows("standing partway", "", model.PatronCaptionPaused)
		r.output(true)
		r.position(38421, true) // after a skip back
		r.wait(700 * time.Millisecond)
		r.shows("playing from there", "39", model.PatronCaptionActive)
	})
	t.Run("playing on without captions", func(t *testing.T) {
		r := playing(t)
		r.output(false)
		for p := int64(9500); p < 60000; p += 20000 {
			r.position(p, false)
			r.wait(20 * time.Second)
		}
		r.shows("not a pause", "", model.PatronCaptionNoCaptions)
		r.output(true)
		r.position(69500, true)
		r.wait(700 * time.Millisecond)
		r.shows("captions again", "70", model.PatronCaptionActive)
	})
	t.Run("unloaded", func(t *testing.T) {
		r := playing(t)
		r.output(false)
		r.m.Handle(Request{Type: ReqTerminateLease})
		r.shows("unloaded", "", model.PatronCaptionWaiting)
	})
}
