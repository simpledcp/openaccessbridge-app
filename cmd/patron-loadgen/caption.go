package main

// The caption WebSocket client: one per caption patron. It holds one
// subscription on the appliance's fan-out hub, so core does the per-client
// work a phone causes — a JSON marshal and a socket write per state — and it
// records when each state arrives so the spread across clients can be read.
// Caption text is read for its length only and never kept.

import (
	"bufio"
	"context"
	"encoding/json"
	"net/url"
	"os"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
)

// firstFrameTimeout bounds the wait for the language frame after the upgrade.
// At the cap the server closes 1013 at once, so this only catches a server
// that upgraded and then said nothing.
const firstFrameTimeout = 10 * time.Second

type captionClient struct {
	r    *runner
	idx  int
	lang string // requested; empty = the server's default

	mu       sync.Mutex
	serving  string
	subSince time.Time // zero while not subscribed
	maxSeq   int64
	haveSeq  bool
	attempts int
}

// covered reports whether this client was subscribed to lang from before since
// until now: the test for "coalesced past a state" (capTable).
func (cc *captionClient) covered(lang string, since time.Time) bool {
	cc.mu.Lock()
	defer cc.mu.Unlock()
	return !cc.subSince.IsZero() && cc.serving == lang && cc.subSince.Before(since)
}

// captionMsg is every caption frame field this tool reads.
type captionMsg struct {
	Type              string `json:"type"`
	Seq               *int64 `json:"seq"`
	Language          string `json:"language"`
	Visible           bool   `json:"visible"`
	Status            string `json:"status"`
	LanguageAvailable bool   `json:"language_available"`
	Text              string `json:"text"` // length only
	Serving           string `json:"serving"`
	Substituted       bool   `json:"substituted"`
}

func (cc *captionClient) loop(ctx context.Context, cookie string, ended *atomic.Bool) {
	cc.r.runSessions(ctx, ended, cc.r.cAgg.reconnect, func() sessionResult {
		return cc.session(ctx, cookie, ended)
	})
}

func (cc *captionClient) session(ctx context.Context, cookie string, ended *atomic.Bool) (res sessionResult) {
	agg := cc.r.cAgg
	agg.inc("attempted")
	cc.mu.Lock()
	retry := cc.attempts > 0
	cc.attempts++
	cc.mu.Unlock()

	q := ""
	if cc.lang != "" {
		q = "lang=" + url.QueryEscape(cc.lang)
	}
	dctx, cancel := context.WithTimeout(ctx, dialTimeout)
	c, resp, err := websocket.Dial(dctx, cc.r.wsURL("/api/caption/ws", q), cc.r.dialOptions(cookie))
	cancel()
	if err != nil {
		if ctx.Err() == nil {
			switch st := httpStatus(resp); st {
			case 0:
				agg.inc("dial_error")
			case 401:
				agg.inc("http_401")
			case 403:
				agg.inc("http_403")
			default:
				agg.inc("http_other")
			}
		}
		return res
	}
	res.opened = true
	c.SetReadLimit(1 << 20)
	defer c.CloseNow()
	// Stop: close politely, the way a page that is navigated away does.
	stop := context.AfterFunc(ctx, func() { _ = c.Close(websocket.StatusNormalClosure, "") })
	defer stop()
	firstTimer := time.AfterFunc(firstFrameTimeout, func() { _ = c.CloseNow() })
	defer firstTimer.Stop()

	subscribed := false
	snapshotPending := false
	defer func() {
		if subscribed {
			cc.mu.Lock()
			cc.subSince = time.Time{}
			cc.mu.Unlock()
			cc.r.subscribed.Add(-1)
		}
	}()
	for {
		_, data, rerr := c.Read(context.Background())
		at := time.Now()
		if rerr != nil {
			code := int(websocket.CloseStatus(rerr))
			switch {
			case ctx.Err() != nil:
				// Our own stop.
			case !subscribed && code == int(websocket.StatusTryAgainLater):
				// Upgraded, then refused at the cap: a refusal, not a connection.
				agg.inc("refused_at_cap")
				if retry {
					agg.inc("retries_at_cap")
				}
			case !subscribed:
				agg.inc("closed_before_language")
				agg.closed(code)
			default:
				agg.closed(code)
			}
			return res
		}
		var m captionMsg
		if json.Unmarshal(data, &m) != nil {
			agg.message("unparseable", len(data), "")
			continue
		}
		agg.message(m.Type, len(data), m.Status)
		switch m.Type {
		case "language":
			if !subscribed {
				firstTimer.Stop()
				subscribed, snapshotPending = true, true
				cc.mu.Lock()
				cc.serving, cc.subSince = m.Serving, at
				cc.mu.Unlock()
				cc.r.subscribed.Add(1)
				agg.subscribedTo(m.Serving, m.Substituted)
			}
		case "state":
			if m.Seq == nil {
				continue
			}
			seq := *m.Seq
			cc.mu.Lock()
			if snapshotPending {
				// The hub re-sends its current state on every subscribe
				// (fanout.Hub.Subscribe); that is not a live publish, so it is
				// neither fan-out spread nor a duplicate — after a reconnect
				// with nothing published meanwhile it carries the seq this
				// client already has, by design. Only a snapshot BEHIND what
				// the client already had is counted, as a duplicate.
				snapshotPending = false
				behind := cc.haveSeq && seq < cc.maxSeq
				if !behind {
					cc.maxSeq, cc.haveSeq = seq, true
				}
				cc.mu.Unlock()
				agg.inc("snapshot_on_subscribe")
				if behind {
					agg.inc("seq_duplicates")
				}
				continue
			}
			dup := cc.haveSeq && seq <= cc.maxSeq
			if !dup {
				cc.maxSeq, cc.haveSeq = seq, true
			}
			lang := cc.serving
			cc.mu.Unlock()
			if m.Language != "" {
				lang = m.Language
			}
			if dup {
				agg.inc("seq_duplicates")
				continue
			}
			cc.r.capTable.observe(cc.idx, lang, seq, m.Visible, at)
		case "show_ended":
			res.terminal = true
			ended.Store(true)
			agg.inc("show_ended")
			cc.r.showEnded.Store(true)
			_ = c.Close(websocket.StatusNormalClosure, "")
			return res
		}
	}
}

// --- same-host delivery delay ---------------------------------------------------

// deliveryOut is the report's delivery-delay block.
type deliveryOut struct {
	Method        string `json:"method"`
	Events        int    `json:"core_events"`
	Matched       int    `json:"matched"`
	Unmatched     int    `json:"unmatched"`
	ToFirstClient pcts   `json:"to_first_client"`
	ToLastClient  pcts   `json:"to_last_client"`
	Note          string `json:"note"`
}

// cueOutEvent is one caption.cue.visible_no_text line from core's log.
type cueOutEvent struct {
	lang string
	at   time.Time
}

// readCueOutEvents reads core's JSON log for the cue-out events between from
// and to. Core emits them inside PublishCue, before delivery, so each one is a
// publish time on the same clock as this tool's arrival times — on the same
// host only.
func readCueOutEvents(path string, from, to time.Time) ([]cueOutEvent, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var out []cueOutEvent
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64<<10), 1<<20)
	for sc.Scan() {
		var line struct {
			Time     string `json:"time"`
			Event    string `json:"event"`
			Language string `json:"language"`
		}
		if json.Unmarshal(sc.Bytes(), &line) != nil || line.Event != "caption.cue.visible_no_text" {
			continue
		}
		t, perr := time.Parse(time.RFC3339Nano, line.Time)
		if perr != nil || t.Before(from) || t.After(to) {
			continue
		}
		out = append(out, cueOutEvent{lang: line.Language, at: t})
	}
	return out, sc.Err()
}

// matchDelivery pairs each core cue-out (L, T) with the earliest unmatched
// visible:false state in language L first seen in (T, T+2 s].
func matchDelivery(events []cueOutEvent, outs []cueOut) *deliveryOut {
	d := &deliveryOut{
		Method: "core_log_cue_out_same_host", Events: len(events),
		Note: "cue-outs only; core logs the event inside PublishCue before delivery, on this host's clock",
	}
	sort.Slice(events, func(i, j int) bool { return events[i].at.Before(events[j].at) })
	sort.Slice(outs, func(i, j int) bool { return outs[i].first.Before(outs[j].first) })
	used := make([]bool, len(outs))
	var first, last hist
	for _, ev := range events {
		found := -1
		for i, o := range outs {
			if used[i] || o.lang != ev.lang || !o.first.After(ev.at) {
				continue
			}
			if o.first.Sub(ev.at) > 2*time.Second {
				break
			}
			found = i
			break
		}
		if found < 0 {
			d.Unmatched++
			continue
		}
		used[found] = true
		d.Matched++
		first.add(outs[found].first.Sub(ev.at))
		last.add(outs[found].last.Sub(ev.at))
	}
	d.ToFirstClient, d.ToLastClient = first.pcts(), last.pcts()
	return d
}
