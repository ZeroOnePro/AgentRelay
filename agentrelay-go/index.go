package main

import (
	"encoding/json"
	"os"
)

const (
	indexFile      = "declarations.json"
	indexVersion   = 1
	indexLimit     = 8 << 20
	symbolsPerFile = 256
)

type indexedSource struct {
	Digest  string   `json:"sha256"`
	Symbols []symbol `json:"symbols"`
	Partial bool     `json:"partial,omitempty"`
}

type declarationIndex struct {
	Version int                      `json:"version"`
	Files   map[string]indexedSource `json:"files"`
}

type indexStats struct {
	Parsed     int  `json:"parsed"`
	Reused     int  `json:"reused"`
	Persistent bool `json:"persistent"`
}

func loadIndex(directory *os.File) declarationIndex {
	if directory != nil {
		data, _, err := readIn(directory, indexFile, indexLimit)
		var result declarationIndex
		if err == nil && json.Unmarshal(data, &result) == nil && result.Version == indexVersion {
			return result
		}
	}
	return declarationIndex{}
}

func saveIndex(directory *os.File, index declarationIndex) bool {
	if directory == nil {
		return false
	}
	data, err := json.Marshal(index)
	if err != nil || len(data) > indexLimit {
		return false
	}
	return replaceIn(directory, indexFile, data, 0600) == nil
}
