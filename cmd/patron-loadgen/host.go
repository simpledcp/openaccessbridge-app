package main

// The generator's own cost and placement. Everything here describes THIS
// process and THIS machine, never the appliance: the appliance's CPU is read on
// the appliance (pidstat, /proc, the ASR harness's own accounting), and mixing
// the two would let a saturated generator pass for an overloaded appliance.

import (
	"bufio"
	"net"
	"os"
	"runtime"
	"runtime/metrics"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// hostInfo is read once at start.
type hostInfo struct {
	hostname    string
	cpuModel    string
	hostCPUs    int
	allowedCPUs string
	allowedN    int
	gomaxprocs  int
}

func readHostInfo() hostInfo {
	h := hostInfo{gomaxprocs: runtime.GOMAXPROCS(0)}
	h.hostname, _ = os.Hostname()
	h.cpuModel = cpuModel()
	h.hostCPUs = countCPUList(readTrim("/sys/devices/system/cpu/online"))
	if h.hostCPUs == 0 {
		h.hostCPUs = runtime.NumCPU()
	}
	h.allowedCPUs = statusField("Cpus_allowed_list")
	h.allowedN = countCPUList(h.allowedCPUs)
	if h.allowedN == 0 {
		// runtime.NumCPU already honours the affinity mask on Linux.
		h.allowedN = runtime.NumCPU()
	}
	return h
}

func readTrim(path string) string {
	b, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

func cpuModel() string {
	f, err := os.Open("/proc/cpuinfo")
	if err != nil {
		return ""
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		if k, v, ok := strings.Cut(sc.Text(), ":"); ok && strings.TrimSpace(k) == "model name" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func statusField(name string) string {
	f, err := os.Open("/proc/self/status")
	if err != nil {
		return ""
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		if k, v, ok := strings.Cut(sc.Text(), ":"); ok && k == name {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

// countCPUList counts a kernel CPU list such as "0-1,6-7" or "4".
func countCPUList(s string) int {
	n := 0
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		lo, hi, isRange := strings.Cut(part, "-")
		a, err := strconv.Atoi(lo)
		if err != nil {
			return 0
		}
		b := a
		if isRange {
			if b, err = strconv.Atoi(hi); err != nil || b < a {
				return 0
			}
		}
		n += b - a + 1
	}
	return n
}

// --- per-sample cost ----------------------------------------------------------

// costSample is one reading of this process's cost, taken at window and
// progress edges and diffed between them.
type costSample struct {
	at        time.Time
	userS     float64
	sysS      float64
	maxRSSMB  float64
	sched     *metrics.Float64Histogram
	udpRcvbuf int64
	udpInErr  int64
	udpOK     bool
}

var schedMetric = []metrics.Sample{{Name: "/sched/latencies:seconds"}}

func sampleCost() costSample {
	c := costSample{at: time.Now()}
	var ru syscall.Rusage
	if syscall.Getrusage(syscall.RUSAGE_SELF, &ru) == nil {
		c.userS = tvSeconds(ru.Utime)
		c.sysS = tvSeconds(ru.Stime)
		c.maxRSSMB = round3(float64(ru.Maxrss) / 1024) // Linux reports KiB
	}
	metrics.Read(schedMetric)
	if schedMetric[0].Value.Kind() == metrics.KindFloat64Histogram {
		h := schedMetric[0].Value.Float64Histogram()
		// metrics.Read reuses the histogram's slices; keep a copy.
		c.sched = &metrics.Float64Histogram{
			Counts:  append([]uint64(nil), h.Counts...),
			Buckets: append([]float64(nil), h.Buckets...),
		}
	}
	c.udpRcvbuf, c.udpInErr, c.udpOK = udpCounters()
	return c
}

func tvSeconds(tv syscall.Timeval) float64 {
	return float64(tv.Sec) + float64(tv.Usec)/1e6
}

func (c costSample) cpuS() float64 { return c.userS + c.sysS }

// cores is the CPU this process used between a and b, in cores.
func cores(a, b costSample) float64 {
	wall := b.at.Sub(a.at).Seconds()
	if wall <= 0 {
		return 0
	}
	return (b.cpuS() - a.cpuS()) / wall
}

// schedQuantiles reads p99 and the highest occupied bucket from the scheduling
// latency histogram accumulated between a and b, in seconds. Every arrival
// time in this report is read by a goroutine, so this is the bound on how much
// of a gap or a spread could be the generator's own scheduling delay.
func schedQuantiles(a, b costSample) (p99, max float64) {
	if b.sched == nil {
		return 0, 0
	}
	counts := append([]uint64(nil), b.sched.Counts...)
	if a.sched != nil && len(a.sched.Counts) == len(counts) {
		for i := range counts {
			counts[i] -= a.sched.Counts[i]
		}
	}
	var total uint64
	for _, c := range counts {
		total += c
	}
	if total == 0 {
		return 0, 0
	}
	upper := func(i int) float64 {
		u := b.sched.Buckets[i+1]
		if u > 1e9 { // +Inf top bucket
			u = b.sched.Buckets[i]
		}
		return u
	}
	rank := uint64(float64(total)*0.99 + 0.5)
	if rank < 1 {
		rank = 1
	}
	var cum uint64
	p99 = -1
	for i, c := range counts {
		if c == 0 {
			continue
		}
		cum += c
		if p99 < 0 && cum >= rank {
			p99 = upper(i)
		}
		max = upper(i)
	}
	if p99 < 0 {
		p99 = max
	}
	return p99, max
}

// udpCounters reads the host-wide UDP receive-buffer and input error counters.
// They are host-wide: on a dedicated generator machine they are its own kernel
// drops; on a shared host they include the appliance's.
func udpCounters() (rcvbuf, inErr int64, ok bool) {
	f, err := os.Open("/proc/net/snmp")
	if err != nil {
		return 0, 0, false
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	var header []string
	for sc.Scan() {
		fields := strings.Fields(sc.Text())
		if len(fields) == 0 || fields[0] != "Udp:" {
			continue
		}
		if header == nil {
			header = fields
			continue
		}
		for i := 1; i < len(fields) && i < len(header); i++ {
			v, _ := strconv.ParseInt(fields[i], 10, 64)
			switch header[i] {
			case "RcvbufErrors":
				rcvbuf = v
			case "InErrors":
				inErr = v
			}
		}
		return rcvbuf, inErr, true
	}
	return 0, 0, false
}

// sameHost reports whether host resolves to an address of one of this
// machine's own interfaces (loopback included).
func sameHost(host string) (bool, error) {
	ips, err := net.LookupIP(host)
	if err != nil {
		return false, err
	}
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return false, err
	}
	for _, ip := range ips {
		if ip.IsLoopback() {
			return true, nil
		}
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok && n.IP.Equal(ip) {
				return true, nil
			}
		}
	}
	return false, nil
}
