// Command cues prints the caption cues of DCP timed-text files (XML, or
// unencrypted MXF) as JSON, read with the appliance's own parser. It is a SPIKE
// tool for spikes/asr/live/compare.py.
package main

import (
	"encoding/json"
	"fmt"
	"os"

	"github.com/simpledcp/openaccessbridge/internal/caption/resolver"
	"github.com/simpledcp/openaccessbridge/internal/caption/timedtext"
)

func main() {
	for _, p := range os.Args[1:] {
		b, err := os.ReadFile(p)
		if err == nil {
			b, err = resolver.Unwrap(b)
		}
		var doc *timedtext.Document
		if err == nil {
			doc, err = timedtext.ParseBytes(b)
		}
		if err != nil {
			fmt.Fprintf(os.Stderr, "cues: %s: %v (an encrypted track cannot be read without its key)\n", p, err)
			os.Exit(1)
		}
		_ = json.NewEncoder(os.Stdout).Encode(map[string]any{"file": p, "language": doc.Language, "cues": doc.Cues, "warnings": doc.Warnings})
	}
}
