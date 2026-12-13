package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDiagnosticsRecognizesCommonTestFailures(t *testing.T) {
	failures := []string{
		"--- FAIL: TestExample (0.00s)",
		"test tests::example ... FAILED",
		"FAILED tests/test_example.py::test_example - AssertionError",
		"> Task :app:test FAILED",
		"FAIL: test_example (example.Tests)",
		"ERROR: test_other (example.Tests)",
		"not ok 1 - example",
	}
	lines := append(append([]string{}, failures...), "--- PASS: TestExample (0.00s)", "test tests::example ... ok", "> Task :app:test UP-TO-DATE", "# fail 1", "ℹ pass 9")
	path := filepath.Join(t.TempDir(), "job.log")
	if err := os.WriteFile(path, []byte(strings.Join(lines, "\n")), 0600); err != nil {
		t.Fatal(err)
	}
	got := diagnostics(path)
	if len(got.Issues) != len(failures) {
		t.Fatalf("issues = %#v; expected %d", got.Issues, len(failures))
	}
	for i, want := range failures {
		if got.Issues[i]["message"] != want {
			t.Errorf("issue %d = %#v; expected %q", i, got.Issues[i], want)
		}
	}
	if got.Counts["fail"] != 1 || got.Counts["pass"] != 9 {
		t.Fatalf("TAP counts = %#v", got.Counts)
	}
}

func TestDiagnosticsBoundsIssuesAndMessage(t *testing.T) {
	path := filepath.Join(t.TempDir(), "job.log")
	line := "FAILED " + strings.Repeat("x", 500)
	if err := os.WriteFile(path, []byte(strings.Repeat(line+"\n", 25)), 0600); err != nil {
		t.Fatal(err)
	}
	got := diagnostics(path)
	if len(got.Issues) != 20 || len([]rune(got.Issues[0]["message"])) != 400 {
		t.Fatalf("diagnostic bounds not applied: count=%d", len(got.Issues))
	}
}
