package rpl

import "testing"

// The form a Christie server sends (2026-12-17), with a second reel added.
const serverRPL = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rpl:ResourcePresentationList xmlns:rpl="http://www.smpte-ra.org/schemas/430-Y/2008/resourcePresentationList" PlayoutID="2">
  <rpl:ReelResources ReelID="urn:uuid:r1" EditRate="24 1" TimelineOffset="0">
    <rpl:ReelResource Id="urn:uuid:a1" ResourceType="ClosedCaption" Language="en" EntryPoint="0" Duration="2400" IntrinsicDuration="2402">
      <rpl:ResourceFile>http://192.0.2.5/a1.xml</rpl:ResourceFile>
    </rpl:ReelResource>
  </rpl:ReelResources>
  <rpl:ReelResources ReelID="urn:uuid:r3" EditRate="24 1" TimelineOffset="7200">
    <rpl:ReelResource Id="urn:uuid:a3" ResourceType="ClosedCaption" Language="" EntryPoint="48" Duration="2400" IntrinsicDuration="2500">
      <rpl:ResourceFile> http://192.0.2.5/a3.xml </rpl:ResourceFile>
    </rpl:ReelResource>
  </rpl:ReelResources>
</rpl:ResourcePresentationList>`

func TestParseServerRPL(t *testing.T) {
	r, err := ParseBytes([]byte(serverRPL))
	if err != nil {
		t.Fatal(err)
	}
	if r.PlayoutID != "2" || !r.OwnTimeline || len(r.Reels) != 2 {
		t.Fatalf("playout %q own timeline %v reels %d", r.PlayoutID, r.OwnTimeline, len(r.Reels))
	}
	a := r.Reels[0].Resources[0]
	if a.ID != "urn:uuid:a1" || !a.IsTimedText() || a.Language != "en" || a.Locator != "http://192.0.2.5/a1.xml" || a.DurationMS() != 100000 {
		t.Errorf("first resource = %+v", a)
	}
	b := r.Reels[1].Resources[0]
	if b.Language != "und" || b.Locator != "http://192.0.2.5/a3.xml" || b.EntryPointMS() != 2000 {
		t.Errorf("second resource = %+v", b)
	}
	// The gap is an uncaptioned reel the server left out: the offset places the next
	// one, not the length of the one before.
	if got := r.ReelOffsetMS(1); got != 300000 {
		t.Errorf("second reel starts at %d ms, want 300000", got)
	}
	if r.ReelIndexAt(299999) != 0 || r.ReelIndexAt(300000) != 1 || r.TotalDurationMS() != 400000 {
		t.Errorf("reel at 299999 = %d, at 300000 = %d, total %d", r.ReelIndexAt(299999), r.ReelIndexAt(300000), r.TotalDurationMS())
	}
}
