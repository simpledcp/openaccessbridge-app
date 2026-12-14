package main

// The JSON report (schema oab-patron-loadgen/1). It reports; it does not judge.
// Pass and fail belong to D47 and the ASR harness, which read the windows.
//
// Three rules hold everywhere below: no caption text (lengths and counts
// only), no token, no SDP or candidate.

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/buildinfo"
)

const reportSchema = "oab-patron-loadgen/1"

type report struct {
	Schema       string       `json:"schema"`
	Tool         toolOut      `json:"tool"`
	Label        string       `json:"label"`
	StartedUTC   string       `json:"started_utc"`
	SteadyUTC    *string      `json:"steady_utc"`
	HoldStartUTC *string      `json:"hold_start_utc"`
	EndedUTC     string       `json:"ended_utc"`
	EndReason    string       `json:"end_reason"`
	Target       targetOut    `json:"target"`
	Config       configOut    `json:"config"`
	Generator    generatorOut `json:"generator"`
	Audio        audioOut     `json:"audio"`
	Captions     captionsOut  `json:"captions"`
	PageLoads    pageLoadsOut `json:"page_loads"`
	Windows      []windowOut  `json:"windows"`
	Flags        []string     `json:"flags"`
	FlagNotes    []string     `json:"flag_notes,omitempty"`
	Limits       []string     `json:"limits"`
}

type toolOut struct {
	Version string `json:"version"`
	Go      string `json:"go"`
}

type targetOut struct {
	Base  string `json:"base"`
	Join  string `json:"join"`  // token | tokenless
	Token string `json:"token"` // always REDACTED or empty
}

type configOut struct {
	WebRTC    int            `json:"webrtc"`
	Feeds     map[string]int `json:"feeds"`
	Captions  int            `json:"captions"`
	Langs     []string       `json:"langs"`
	RampPerS  float64        `json:"ramp_per_s"`
	DurationS float64        `json:"duration_s"`
	Iface     string         `json:"iface"`
	UDPPorts  string         `json:"udp_ports"`
	SRTP      string         `json:"srtp"`
	SRTPOffer []string       `json:"srtp_offer"`
	MDNS      string         `json:"mdns"`
	FetchPage bool           `json:"fetch_page"`
	// AudioRetryAtCapS is non-zero only when the run re-offered after audio
	// refusals, which phones do not do.
	AudioRetryAtCapS float64 `json:"audio_retry_at_cap_s"`
	Reconnect        bool    `json:"reconnect"`
	ProgressS        float64 `json:"progress_s"`
	WindowS          float64 `json:"window_s"`
	CoreLog          bool    `json:"core_log"`
}

type generatorOut struct {
	Hostname             string  `json:"hostname"`
	CPUModel             string  `json:"cpu_model"`
	HostCPUs             int     `json:"host_cpus"`
	AllowedCPUs          string  `json:"allowed_cpus"`
	AllowedCPUCount      int     `json:"allowed_cpu_count"`
	GOMAXPROCS           int     `json:"gomaxprocs"`
	SameHostAsTarget     bool    `json:"same_host_as_target"`
	CPUUserS             float64 `json:"cpu_user_s"`
	CPUSysS              float64 `json:"cpu_sys_s"`
	CPUCoresMean         float64 `json:"cpu_cores_mean"`
	CPUCoresMaxWindow    float64 `json:"cpu_cores_max_window"`
	CPUShareOfAllowedMax float64 `json:"cpu_share_of_allowed_max"`
	CPUMsPerClientS      float64 `json:"cpu_ms_per_client_s"`
	ClientSeconds        float64 `json:"client_seconds"`
	MaxRSSMB             float64 `json:"max_rss_mb"`
	GoroutinesMax        int     `json:"goroutines_max"`
	SchedLatencyP99MS    float64 `json:"sched_latency_p99_ms"`
	SchedLatencyMaxMS    float64 `json:"sched_latency_max_ms"`
	UDPRcvbufErrorsDelta int64   `json:"udp_rcvbuf_errors_delta"`
	UDPInErrorsDelta     int64   `json:"udp_inerrors_delta"`
	UDPCountersScope     string  `json:"udp_counters_scope"`
	Note                 string  `json:"note"`
}

type audioOut struct {
	Target                  int                   `json:"target"`
	Joins                   audioJoinsOut         `json:"joins"`
	JoinMS                  map[string]pcts       `json:"join_ms"`
	ConnectedMinDuringHold  *int64                `json:"connected_min_during_hold"`
	Drops                   map[string]any        `json:"drops"`
	Reconnects              int64                 `json:"reconnects"`
	DisconnectedEvents      int64                 `json:"disconnected_events"`
	DisconnectedMSMax       float64               `json:"disconnected_ms_max"`
	StreamUnavailableEvents []unavailableEvent    `json:"stream_unavailable_events"`
	StreamUnavailableTotal  int64                 `json:"stream_unavailable_total"`
	ByStream                map[string]*streamOut `json:"by_stream"`
	PionLogCounts           map[string]int64      `json:"pion_log_counts"`
	// SRTPNegotiatedDerived counts connected sessions by the SRTP profile
	// derived from the answer's DTLS role and both offer lists.
	SRTPNegotiatedDerived map[string]int64 `json:"srtp_negotiated_derived"`
	NotMeasured           []string         `json:"not_measured"`
	Notes                 []string         `json:"notes"`
}

type audioJoinsOut struct {
	Attempted             int64            `json:"attempted"`
	Connected             int64            `json:"connected"`
	RefusedAtCap          int64            `json:"refused_at_cap"`
	RefusedUnavailable    int64            `json:"refused_unavailable"`
	RefusedFailed         int64            `json:"refused_failed"`
	RefusedUnclassified   int64            `json:"refused_unclassified"`
	IdleAfterRefusal      int64            `json:"idle_after_refusal"`
	IdleSocketClosed      int64            `json:"idle_socket_closed"`
	Failed                map[string]int64 `json:"failed"`
	FailedDetail          map[string]int64 `json:"failed_detail"`
	RefusalSentences      map[string]int64 `json:"refusal_sentences"`
	NotAvailableSentences map[string]int64 `json:"not_available_sentences"`
}

type streamOut struct {
	Clients        int      `json:"clients"`
	Codec          string   `json:"codec"`
	RTP            rtpOut   `json:"rtp"`
	ArrivalGapMS   pcts     `json:"arrival_gap_ms"`
	GapsOver100ms  int64    `json:"gaps_over_100ms"`
	JitterMS       meanMax  `json:"jitter_ms"`
	FanoutSpreadMS pcts     `json:"fanout_spread_ms"`
	Opus           opusOut  `json:"opus"`
	PionCrosscheck crossOut `json:"pion_crosscheck"`
	ListeningS     float64  `json:"listening_client_s"`
}

type rtpOut struct {
	Packets             int64   `json:"packets"`
	Bytes               int64   `json:"bytes"`
	PPSMeanPerClient    float64 `json:"pps_mean_per_client"`
	Expected            int64   `json:"expected"`
	Lost                int64   `json:"lost"`
	LossPct             float64 `json:"loss_pct"`
	Duplicates          int64   `json:"duplicates"`
	Reordered           int64   `json:"reordered"`
	TooLate             int64   `json:"too_late"`
	MaxConsecutiveLost  int64   `json:"max_consecutive_lost"`
	LostAllClients      int64   `json:"lost_all_clients"`
	LostSomeClients     int64   `json:"lost_some_clients"`
	MissedClientPackets int64   `json:"missed_client_packets"`
	OutageGaps          int64   `json:"outage_gaps"`
	SequenceRestarts    int64   `json:"sequence_restarts"`
	LateAfterFinal      int64   `json:"late_after_final"`
	LateMS              pcts    `json:"late_ms"`
}

type meanMax struct {
	Mean float64 `json:"mean"`
	Max  float64 `json:"max"`
}

type opusOut struct {
	FrameMS          map[string]int64 `json:"frame_ms"`
	Share10ms        float64          `json:"share_10ms"`
	PayloadBytesMean float64          `json:"payload_bytes_mean"`
	PayloadBytesMax  int64            `json:"payload_bytes_max"`
	PayloadsLE3Bytes int64            `json:"payloads_le_3_bytes"`
}

type crossOut struct {
	PacketsLostSum         int64   `json:"packets_lost_sum"`
	JitterMSMax            float64 `json:"jitter_ms_max"`
	TransportBytesReceived uint64  `json:"transport_bytes_received"`
}

type pageLoadsOut struct {
	Enabled bool             `json:"enabled"`
	OK      map[string]int64 `json:"ok"`
	Failed  map[string]int64 `json:"failed"`
	PerJoin pcts             `json:"per_patron_ms"`
	Note    string           `json:"note"`
}

type captionsOut struct {
	Target                  int                `json:"target"`
	Joins                   map[string]int64   `json:"joins"`
	SubscribedMinDuringHold *int64             `json:"subscribed_min_during_hold"`
	Closes                  map[string]int64   `json:"closes"`
	ShowEnded               int64              `json:"show_ended"`
	Reconnects              int64              `json:"reconnects"`
	Messages                captionMsgsOut     `json:"messages"`
	ByLanguage              map[string]langOut `json:"by_language"`
	Seq                     seqOut             `json:"seq"`
	SpreadMS                pcts               `json:"spread_ms"`
	DeliveryMS              *deliveryOut       `json:"delivery_ms"`
	DeliveryNote            string             `json:"delivery_note"`
}

type captionMsgsOut struct {
	Total     int64            `json:"total"`
	ByType    map[string]int64 `json:"by_type"`
	ByStatus  map[string]int64 `json:"by_status"`
	BytesMean float64          `json:"bytes_mean"`
	BytesMax  int64            `json:"bytes_max"`
}

type langOut struct {
	Subscriptions      int64   `json:"subscriptions"`
	DistinctSeq        int64   `json:"distinct_seq"`
	StateChangesPerMin float64 `json:"state_changes_per_min"`
	Substituted        int64   `json:"substituted"`
}

type seqOut struct {
	Duplicates          int64  `json:"duplicates"`
	SnapshotOnSubscribe int64  `json:"snapshot_on_subscribe"`
	CoalescedByDesign   int64  `json:"coalesced_by_design"`
	LateAfterFinal      int64  `json:"late_after_final"`
	LateMS              pcts   `json:"late_ms"`
	Note                string `json:"note"`
}

type windowOut struct {
	StartUTC              string   `json:"start_utc"`
	EndUTC                string   `json:"end_utc"`
	Phase                 string   `json:"phase"`
	AudioConnectedMin     int64    `json:"audio_connected_min"`
	AudioConnectedEnd     int64    `json:"audio_connected_end"`
	AudioPkts             int64    `json:"audio_pkts"`
	AudioLost             int64    `json:"audio_lost"`
	GapP99MS              float64  `json:"gap_p99_ms"`
	GapMaxMS              float64  `json:"gap_max_ms"`
	FanoutSpreadP95MS     float64  `json:"fanout_spread_p95_ms"`
	CaptionsSubscribedMin int64    `json:"captions_subscribed_min"`
	CaptionsSubscribedEnd int64    `json:"captions_subscribed_end"`
	CaptionMsgs           int64    `json:"caption_msgs"`
	CaptionSpreadP95MS    float64  `json:"caption_spread_p95_ms"`
	GenCPUCores           float64  `json:"gen_cpu_cores"`
	GenRSSMB              float64  `json:"gen_rss_mb"`
	GenSchedP99MS         float64  `json:"gen_sched_p99_ms"`
	GenSchedMaxMS         float64  `json:"gen_sched_max_ms"`
	UDPRcvbufErrors       int64    `json:"udp_rcvbuf_errors"`
	Flags                 []string `json:"flags"`
}

// limits are stated in every report, so a reader of the JSON alone cannot take
// a figure for more than it is.
var reportLimits = []string{
	"the generator's own CPU is reported here; the appliance's is not measured by this tool",
	"page loads (fetch_page) fetch each asset once per patron, uncached, and nothing the browser would fetch besides",
	"no SSE fallback: SSE fan-out is not generated",
	"refusals are classified by fixed patron copy; drift lands in refused_unclassified with the sentence kept",
	"srtp_negotiated_derived is derived from the answer's a=setup and both profile lists (media's is pion's default); pion does not expose the negotiated profile",
	"mdns gather needs multicast between this machine and the appliance, as phones do; if pion cannot open mDNS it falls back to plain IPs and logs an error, counted in pion_log_counts",
}

// toolInfo is the version the Makefile stamps (internal/buildinfo).
func toolInfo() toolOut {
	return toolOut{Version: buildinfo.Version, Go: runtime.Version()}
}

func r1(v float64) float64 { return math.Round(v*10) / 10 }

func strPtr(s string) *string { return &s }

// writeReport writes the report atomically: a reader never sees half a file.
func writeReport(path string, rep *report) error {
	b, err := json.MarshalIndent(rep, "", " ")
	if err != nil {
		return err
	}
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".patron-loadgen-*.json")
	if err != nil {
		return err
	}
	name := tmp.Name()
	if _, err := tmp.Write(append(b, '\n')); err != nil {
		tmp.Close()
		os.Remove(name)
		return err
	}
	if err := tmp.Close(); err != nil {
		os.Remove(name)
		return err
	}
	if err := os.Chmod(name, 0o644); err != nil {
		os.Remove(name)
		return err
	}
	return os.Rename(name, path)
}

// checkWritable proves --out can be written before any client starts.
func checkWritable(path string) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".patron-loadgen-check-*")
	if err != nil {
		return fmt.Errorf("--out %s is not writable: %w", path, err)
	}
	tmp.Close()
	return os.Remove(tmp.Name())
}

// allFlags is every flag the report can carry, in the order it lists them.
var allFlags = []string{
	"SAME_HOST", "UNPINNED_ON_APPLIANCE_HOST", "GENERATOR_SATURATED", "GENERATOR_SCHED_LATE",
	"UDP_RCVBUF_ERRORS", "NOT_ALL_JOINED", "CLIENTS_DROPPED_DURING_HOLD", "SHOW_ENDED",
}

var audioFailBuckets = []string{
	"join_http", "page_http", "ws_dial", "ws_closed_early", "not_available", "answer_timeout",
	"set_remote_failed", "ice_dtls_failed", "ice_dtls_timeout", "no_rtp", "generator_error",
}

var captionJoinBuckets = []string{
	"attempted", "subscribed", "refused_at_cap", "retries_at_cap", "http_401", "http_403",
	"http_other", "dial_error", "closed_before_language", "join_http", "page_http",
}

func (r *runner) buildReport(endReason string, end time.Time) *report {
	cfg := r.cfg
	endCost := sampleCost()
	r.tmu.Lock()
	holdStart := r.holdStart
	r.tmu.Unlock()

	rep := &report{
		Schema: reportSchema, Tool: toolInfo(), Label: cfg.label,
		StartedUTC: utc(r.started), EndedUTC: utc(end), EndReason: endReason,
		Target: targetOut{Base: r.origin, Join: "tokenless"},
		Config: configOut{
			WebRTC: cfg.webrtc, Feeds: map[string]int{}, Captions: cfg.captions, Langs: cfg.langs,
			RampPerS: cfg.rampPerS, DurationS: cfg.duration.Seconds(), Iface: cfg.iface,
			UDPPorts: fmt.Sprintf("%d-%d", cfg.udpMin, cfg.udpMax), SRTP: cfg.srtp, SRTPOffer: []string{},
			MDNS: cfg.mdns, FetchPage: cfg.fetchPage, AudioRetryAtCapS: cfg.audioRetryAtCap.Seconds(),
			Reconnect: cfg.reconnect, ProgressS: cfg.progress.Seconds(), WindowS: cfg.window.Seconds(),
			CoreLog: cfg.coreLog != "",
		},
		Windows: r.windows,
		Limits:  reportLimits,
	}
	if rep.Config.Langs == nil {
		rep.Config.Langs = []string{}
	}
	if rep.Windows == nil {
		rep.Windows = []windowOut{}
	}
	if cfg.token {
		rep.Target.Join, rep.Target.Token = "token", "REDACTED"
	}
	for _, a := range r.audio {
		rep.Config.Feeds[a.stream]++
	}
	if !r.steadyAt.IsZero() {
		rep.SteadyUTC = strPtr(utc(r.steadyAt))
	}
	if !holdStart.IsZero() {
		rep.HoldStartUTC = strPtr(utc(holdStart))
	}
	rep.Generator = r.generatorReport(endCost)
	rep.Audio = r.audioReport(holdStart, end)
	rep.Captions = r.captionReport(end)
	rep.PageLoads = r.pageReport()
	for _, p := range srtpOffers[cfg.srtp] {
		rep.Config.SRTPOffer = append(rep.Config.SRTPOffer, srtpName(p))
	}
	if cfg.mdns == "off" && cfg.webrtc > 0 {
		rep.Limits = append(append([]string(nil), rep.Limits...),
			"mdns off: this run offered plain host IPs, so media did none of the per-peer .local resolution a phone's candidates cost it")
	}
	if !cfg.fetchPage {
		rep.Limits = append(append([]string(nil), rep.Limits...),
			"fetch_page off: patrons stopped at the QR redirect; the page, its assets and /api/caption/languages were not loaded")
	}
	if cfg.audioRetryAtCap > 0 {
		rep.Limits = append(append([]string(nil), rep.Limits...),
			"audio_retry_at_cap: refused audio clients re-offered, which the patron page never does; refusal counts and media's work are above a phone's")
	}

	if r.steadyAt.IsZero() {
		r.flagged["NOT_ALL_JOINED"] = true
	} else if (cfg.webrtc > 0 && r.minRecvHold >= 0 && r.minRecvHold < int64(cfg.webrtc)) ||
		(cfg.captions > 0 && r.minSubHold >= 0 && r.minSubHold < int64(cfg.captions)) {
		r.flagged["CLIENTS_DROPPED_DURING_HOLD"] = true
	}
	if r.showEnded.Load() {
		r.flagged["SHOW_ENDED"] = true
	}
	rep.Flags = []string{}
	for _, f := range allFlags {
		if r.flagged[f] {
			rep.Flags = append(rep.Flags, f)
		}
	}
	if r.flagged["GENERATOR_SATURATED"] || r.flagged["GENERATOR_SCHED_LATE"] || r.flagged["UDP_RCVBUF_ERRORS"] {
		rep.FlagNotes = append(rep.FlagNotes,
			"loss, gaps and spread in a window carrying a GENERATOR_* or UDP_RCVBUF_ERRORS flag cannot be pinned on the appliance")
	}
	if r.flagged["SAME_HOST"] {
		rep.FlagNotes = append(rep.FlagNotes,
			"same host: packets never left the kernel (no NIC, switch or radio), and the generator shared the appliance's machine")
	}
	return rep
}

func (r *runner) generatorReport(endCost costSample) generatorOut {
	g := generatorOut{
		Hostname: r.host.hostname, CPUModel: r.host.cpuModel, HostCPUs: r.host.hostCPUs,
		AllowedCPUs: r.host.allowedCPUs, AllowedCPUCount: r.host.allowedN, GOMAXPROCS: r.host.gomaxprocs,
		SameHostAsTarget: r.sameHost,
		CPUUserS:         round3(endCost.userS - r.startCost.userS),
		CPUSysS:          round3(endCost.sysS - r.startCost.sysS),
		CPUCoresMean:     round3(cores(r.startCost, endCost)),
		ClientSeconds:    r1(r.clientSeconds),
		MaxRSSMB:         endCost.maxRSSMB,
		GoroutinesMax:    r.goroutinesMax,
		UDPCountersScope: "host-wide",
		Note:             "this generator's own cost; the appliance's CPU is not measured by this tool",
	}
	for _, c := range r.winCores {
		g.CPUCoresMaxWindow = math.Max(g.CPUCoresMaxWindow, round3(c))
	}
	if r.host.allowedN > 0 {
		g.CPUShareOfAllowedMax = round3(g.CPUCoresMaxWindow / float64(r.host.allowedN))
	}
	if r.clientSeconds > 0 {
		g.CPUMsPerClientS = round3((endCost.cpuS() - r.startCost.cpuS()) * 1000 / r.clientSeconds)
	}
	p99, mx := schedQuantiles(r.startCost, endCost)
	g.SchedLatencyP99MS, g.SchedLatencyMaxMS = ms(p99), ms(mx)
	if endCost.udpOK && r.startCost.udpOK {
		g.UDPRcvbufErrorsDelta = endCost.udpRcvbuf - r.startCost.udpRcvbuf
		g.UDPInErrorsDelta = endCost.udpInErr - r.startCost.udpInErr
	} else {
		g.UDPCountersScope = "unavailable (no /proc/net/snmp)"
	}
	if g.UDPRcvbufErrorsDelta > 0 {
		r.flagged["UDP_RCVBUF_ERRORS"] = true
	}
	return g
}

func (r *runner) audioReport(holdStart, end time.Time) audioOut {
	agg := r.aAgg
	agg.mu.Lock()
	defer agg.mu.Unlock()
	out := audioOut{
		Target: r.cfg.webrtc,
		Joins: audioJoinsOut{
			Attempted: agg.c["attempted"], Connected: agg.c["connected"],
			RefusedAtCap: agg.c["refused_at_cap"], RefusedUnavailable: agg.c["refused_unavailable"],
			RefusedFailed: agg.c["refused_failed"], RefusedUnclassified: agg.c["refused_unclassified"],
			IdleAfterRefusal: agg.c["idle_after_refusal"], IdleSocketClosed: agg.c["idle_socket_closed"],
			Failed: map[string]int64{}, FailedDetail: agg.failedSt,
			RefusalSentences: agg.sentences, NotAvailableSentences: agg.notAvail,
		},
		JoinMS: map[string]pcts{
			"dial_to_offer": agg.dialToOffer.pcts(), "offer_to_answer": agg.offerToAnswer.pcts(),
			"answer_to_connected": agg.answerToConnected.pcts(), "connected_to_first_rtp": agg.connectedToFirstRTP.pcts(),
			"total": agg.total.pcts(),
		},
		Drops: map[string]any{
			"ws_closed": agg.wsCloses, "peer_failed": agg.drops["peer_failed"], "peer_closed": agg.drops["peer_closed"],
			"rtp_stall": agg.drops["rtp_stall"], "show_ended": agg.drops["show_ended"],
		},
		Reconnects:              agg.c["reconnects"],
		DisconnectedEvents:      agg.disconnectedEvents,
		DisconnectedMSMax:       ms(agg.disconnectedMax.Seconds()),
		StreamUnavailableEvents: agg.unavailable,
		StreamUnavailableTotal:  agg.unavailableTotal,
		ByStream:                map[string]*streamOut{},
		PionLogCounts:           r.pionLogs.snapshot(),
		SRTPNegotiatedDerived:   agg.srtp,
		NotMeasured:             []string{"one-way delay", "glass-to-ear latency (D10)", "phone jitter buffer"},
		Notes: []string{
			"attempted counts every join attempt, reconnects included",
			"lost excludes loss after a session's last packet; max_consecutive_lost is an upper bound (a reorder may fill it)",
			"lost_all_clients: packets no receiving client got (upstream of the fan-out, or generator-wide); outage_gaps: holes over 10 s and sequence_restarts, counted as outages rather than loss",
			"sequence_restarts: the stream jumped to a new sequence and timestamp space (a republished encoder); nothing is judged across the jump",
			"fanout_spread_ms and the cross-client loss figures cover arrivals within 2 s of a packet's first client; a later one is late_after_final (late_ms from the first client) and is taken back out of missed_client_packets",
			"pion_log_counts: the generator's own pion warnings and errors by scope; their text is not kept",
			"lost_some_clients and missed_client_packets are judged against the clients receiving when the packet first arrived, so they are approximate while clients join or leave",
		},
	}
	for _, b := range audioFailBuckets {
		out.Joins.Failed[b] = agg.failed[b]
	}
	if out.StreamUnavailableEvents == nil {
		out.StreamUnavailableEvents = []unavailableEvent{}
	}
	if r.minRecvHold >= 0 {
		v := r.minRecvHold
		out.ConnectedMinDuringHold = &v
	}
	for _, name := range sortedKeys(r.streams) {
		out.ByStream[name] = r.streamReport(r.streams[name])
	}
	return out
}

func (r *runner) streamReport(st *streamState) *streamOut {
	so := &streamOut{Clients: st.clients, Opus: opusOut{FrameMS: map[string]int64{}}}
	var gaps hist
	var jitSum float64
	var jitN, paySum int64
	var listen float64
	for _, a := range r.audio {
		if a.st != st {
			continue
		}
		s := &a.stats
		s.mu.Lock()
		s.foldLocked()
		so.RTP.Packets += s.packets
		so.RTP.Bytes += s.bytes
		so.RTP.Expected += s.accExpected
		so.RTP.Lost += s.accExpected - s.accUnique
		so.RTP.Duplicates += s.accDups
		so.RTP.Reordered += s.accReordered
		so.RTP.TooLate += s.accLate
		so.RTP.MaxConsecutiveLost = max(so.RTP.MaxConsecutiveLost, s.maxRun)
		gaps.merge(&s.gaps)
		so.GapsOver100ms += s.gapsOver100
		jitSum += s.jitSumS
		jitN += s.jitN
		so.JitterMS.Max = math.Max(so.JitterMS.Max, ms(s.jitMaxS))
		for k, v := range s.opus {
			so.Opus.FrameMS[k] += v
		}
		paySum += s.paySum
		so.Opus.PayloadBytesMax = max(so.Opus.PayloadBytesMax, s.payMax)
		so.Opus.PayloadsLE3Bytes += s.payLE3
		if s.codec != "" && so.Codec == "" {
			so.Codec = s.codec
		} else if s.codec != "" && s.codec != so.Codec {
			so.Codec = "mixed"
		}
		so.PionCrosscheck.PacketsLostSum += s.crossLost
		so.PionCrosscheck.JitterMSMax = math.Max(so.PionCrosscheck.JitterMSMax, ms(s.crossJitS))
		so.PionCrosscheck.TransportBytesReceived += s.crossBytes
		listen += s.listenS
		s.mu.Unlock()
	}
	if so.RTP.Expected > 0 {
		so.RTP.LossPct = round3(100 * float64(so.RTP.Lost) / float64(so.RTP.Expected))
	}
	if listen > 0 {
		so.RTP.PPSMeanPerClient = r1(float64(so.RTP.Packets) / listen)
	}
	so.ListeningS = r1(listen)
	so.ArrivalGapMS = gaps.pcts()
	if jitN > 0 {
		so.JitterMS.Mean = ms(jitSum / float64(jitN))
	}
	if so.RTP.Packets > 0 {
		so.Opus.PayloadBytesMean = r1(float64(paySum) / float64(so.RTP.Packets))
	}
	var frames int64
	for _, v := range so.Opus.FrameMS {
		frames += v
	}
	if frames > 0 {
		so.Opus.Share10ms = round3(float64(so.Opus.FrameMS["10"]) / float64(frames))
	}
	t := st.table
	t.mu.Lock()
	so.FanoutSpreadMS = t.spreadTotal.pcts()
	so.RTP.LostAllClients = t.lostAll
	so.RTP.LostSomeClients = t.lostSome
	so.RTP.MissedClientPackets = t.clientMisses
	so.RTP.OutageGaps = t.outageGaps
	so.RTP.SequenceRestarts = t.restarts
	so.RTP.LateAfterFinal = t.lateAfterFinal
	so.RTP.LateMS = t.late.pcts()
	t.mu.Unlock()
	return so
}

func (r *runner) pageReport() pageLoadsOut {
	p := r.pages
	p.mu.Lock()
	defer p.mu.Unlock()
	out := pageLoadsOut{Enabled: r.cfg.fetchPage, OK: map[string]int64{}, Failed: map[string]int64{},
		PerJoin: p.dur.pcts(),
		Note:    "per patron, after the QR redirect: the page, patron.css, patron.js and, when the page drew a language selector, /api/caption/languages; failed keys are kind:HTTP status (0 = transport error)"}
	for k, v := range p.ok {
		out.OK[k] = v
	}
	for k, v := range p.failed {
		out.Failed[k] = v
	}
	return out
}

func (r *runner) captionReport(end time.Time) captionsOut {
	agg := r.cAgg
	agg.mu.Lock()
	out := captionsOut{
		Target: r.cfg.captions, Joins: map[string]int64{}, Closes: agg.closes,
		ShowEnded: agg.c["show_ended"], Reconnects: agg.c["reconnects"],
		Messages:   captionMsgsOut{Total: agg.msgs, ByType: agg.byType, ByStatus: agg.byStatus, BytesMax: agg.bytesMax},
		ByLanguage: map[string]langOut{},
		Seq: seqOut{
			Duplicates: agg.c["seq_duplicates"], SnapshotOnSubscribe: agg.c["snapshot_on_subscribe"],
			Note: "coalescing is latest-state delivery by design, not loss; the state re-sent on every subscribe is counted as snapshot_on_subscribe and kept out of the spread and the duplicates; " +
				"spread_ms and delivery_ms cover arrivals within 5 s of a state's first client; a later arrival is late_after_final, with late_ms measured from the first client (unknown, and not in late_ms, once a state is over 5 min old), and is not counted as coalesced",
		},
	}
	for _, b := range captionJoinBuckets {
		out.Joins[b] = agg.c[b]
	}
	if agg.msgs > 0 {
		out.Messages.BytesMean = r1(float64(agg.bytesSum) / float64(agg.msgs))
	}
	for lang, n := range agg.clientsLang {
		out.ByLanguage[lang] = langOut{Subscriptions: n, Substituted: agg.substituted[lang]}
	}
	firstSub := make(map[string]time.Time, len(agg.firstSub))
	for k, v := range agg.firstSub {
		firstSub[k] = v
	}
	agg.mu.Unlock()

	t := r.capTable
	t.mu.Lock()
	for lang, n := range t.distinct {
		lo := out.ByLanguage[lang]
		lo.DistinctSeq = n
		// Over the time the language was watched, not from its first
		// publish: a rate from the first publish overstates a sparse source.
		from, ok := firstSub[lang]
		if !ok {
			from = t.firstSeen[lang]
		}
		if mins := end.Sub(from).Minutes(); mins > 0 {
			lo.StateChangesPerMin = r1(float64(n) / mins)
		}
		out.ByLanguage[lang] = lo
	}
	out.Seq.CoalescedByDesign = t.coalesced
	out.Seq.LateAfterFinal = t.lateAfterFinal
	out.Seq.LateMS = t.late.pcts()
	out.SpreadMS = t.spreadTotal.pcts()
	cueOuts := append([]cueOut(nil), t.cueOuts...)
	t.mu.Unlock()

	if r.minSubHold >= 0 {
		v := r.minSubHold
		out.SubscribedMinDuringHold = &v
	}
	switch {
	case !r.sameHost:
		out.DeliveryNote = "not measured: generator is not on the appliance host (no shared clock)"
	case r.cfg.coreLog == "":
		out.DeliveryNote = "not measured: no --core-log given"
	default:
		events, err := readCueOutEvents(r.cfg.coreLog, r.started, end)
		if err != nil {
			out.DeliveryNote = "not measured: core log unreadable: " + err.Error()
			break
		}
		out.DeliveryMS = matchDelivery(events, cueOuts)
		out.DeliveryNote = "measured on one clock: this host's"
	}
	return out
}
