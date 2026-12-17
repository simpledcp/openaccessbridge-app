package acsp

// Starting and pausing on a server that has no play state of its own (D54).
//
// What a Christie server was recorded doing when a film starts: captions on, the
// start position at once, and the same position again when the picture moves. After
// a skip it said captions on 2.7 s before the picture moved, and the next thing it
// sent was a position that had moved. Counting from "captions on" therefore ran
// captions early. A film that was standing partway moved at once, with nothing sent to
// confirm it. A pause is only "captions off".

import (
	"time"

	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

const (
	// startPatience is how long a start may stay unproven. A server that says nothing
	// more must not hold captions back for longer. The longest wait seen is 2.7 s.
	startPatience = 4 * time.Second
	// sameStart is a repeat that comes with the first word and proves nothing.
	sameStart = 100 * time.Millisecond
	// unmovedMS is less than one frame at 24 per second.
	unmovedMS = 40
	// runningSlackMS is how far a moving position may be ahead of the time elapsed.
	runningSlackMS = 500
	// offRunningFor is how long a position must move with captions off before it is a
	// film without captions and not one about to resume.
	offRunningFor = 5 * time.Second
)

type heldStart struct {
	posMS int64
	since time.Time
}

// startFrom takes a position while a film is starting. Captions stay at the start
// position until the server shows that the picture is moving.
func (m *Machine) startFrom(req Request) {
	if m.held == nil && m.state == model.StatePaused {
		m.release(req.TimelineMS)
		return
	}
	now := m.clock()
	pos, at := req.TimelineMS-req.lagMS, now.Add(-time.Duration(req.lagMS)*time.Millisecond)
	if h := m.held; h != nil {
		moved, elapsed := pos-h.posMS, at.Sub(h.since)
		if moved > -unmovedMS && moved < unmovedMS {
			if elapsed < sameStart {
				return
			}
			m.release(req.TimelineMS)
			return
		}
		if moved > 0 && moved <= elapsed.Milliseconds()+runningSlackMS {
			m.release(req.TimelineMS)
			return
		}
		// A jump: the film was cued somewhere else and starts from there.
	}
	m.held = &heldStart{posMS: pos, since: at}
	m.ctrl.Hold(pos)
}

func (m *Machine) release(posMS int64) {
	m.held = nil
	m.ctrl.Play(posMS)
}

func (m *Machine) releaseOverdueStart(now time.Time) {
	if m.held == nil || now.Sub(m.held.since) < startPatience {
		return
	}
	m.timelineMS = m.held.posMS + now.Sub(m.held.since).Milliseconds()
	m.release(m.timelineMS)
	m.log.Info(logging.EvStateTransition, logging.Field("phase", "start_assumed"))
}

// offTrack is the position while captions are switched off.
type offTrack struct {
	known bool
	posMS int64
	at    time.Time
	// running: a film is playing without captions.
	running bool
}

// switchedOff handles captions going off: a pause if a film was playing.
func (m *Machine) switchedOff() {
	wasPlaying := m.state == model.StatePlaying && m.currentRPL != nil
	m.held, m.off = nil, offTrack{}
	if wasPlaying {
		m.pausedByServer()
		return
	}
	switch {
	case m.state == model.StatePaused:
	case m.currentRPL != nil:
		m.ctrl.SetPatronStatus(model.PatronCaptionWaiting) // cued up, not started
	default:
		m.ctrl.SetPatronStatus(model.PatronCaptionNoCaptions)
	}
}

func (m *Machine) pausedByServer() {
	m.ctrl.Pause()
	m.state = model.StatePaused
}

// positionWhileOff tells a film standing partway through from one that is playing
// without captions. At position 0 it is only cued up.
func (m *Machine) positionWhileOff(posMS int64) {
	if m.off.running || m.currentRPL == nil || posMS <= 0 {
		return
	}
	if m.state != model.StatePaused {
		m.ctrl.Hold(posMS)
		m.pausedByServer()
	} else {
		m.ctrl.SeekTo(posMS) // moved while standing; it resumes from there
	}
	now := m.clock()
	if !m.off.known {
		m.off = offTrack{known: true, posMS: posMS, at: now}
		return
	}
	elapsed, moved := now.Sub(m.off.at), posMS-m.off.posMS
	diff := moved - elapsed.Milliseconds()
	switch {
	case diff < -runningSlackMS || diff > runningSlackMS:
		m.off.posMS, m.off.at = posMS, now // a jump, or standing still
	case elapsed >= offRunningFor:
		m.off.running = true
		m.state = model.StatePlaying
		m.ctrl.Play(posMS)
		m.ctrl.SetPatronStatus(model.PatronCaptionNoCaptions)
	}
}
