package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestRecordsSkipsDamagedJobAfterStartup(t *testing.T) {
	state := filepath.Join(t.TempDir(), "state")
	if err := os.Mkdir(state, 0o700); err != nil {
		t.Fatal(err)
	}
	p := &Project{name: "p", state: state}
	good := Job{ID: newID(), RequestID: "r1", Status: "succeeded", CreatedAt: 1}
	if err := p.save(good); err != nil {
		t.Fatal(err)
	}
	bad := newID()
	if err := os.WriteFile(filepath.Join(state, bad+".job"), []byte(`{"id":`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := p.records(true); err == nil {
		t.Fatal("startup load accepted a damaged job record")
	}
	list, err := p.records(false)
	if err != nil || len(list) != 1 || list[0].ID != good.ID {
		t.Fatalf("records = %v, %v", list, err)
	}
	if _, err := os.Stat(filepath.Join(state, bad+".job.corrupt")); err != nil {
		t.Fatalf("damaged record not set aside: %v", err)
	}
	if list, err := p.records(true); err != nil || len(list) != 1 {
		t.Fatalf("records after set-aside = %v, %v", list, err)
	}
}
