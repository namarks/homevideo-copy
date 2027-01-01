package main

// What is remembered: the settings, and for every file of the card how far it has come. Both are
// JSON in one folder that only this user can read; passwords are elsewhere (secret.go).

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

type settings struct {
	Site        string   `json:"site"`         // https://…, where the photos go
	Login       string   `json:"login"`        // who is signed in there
	Keeper      *string  `json:"keeper"`       // who sees private things there too
	User        string   `json:"camera_user"`  // what the camera shows
	Fingerprint string   `json:"camera"`       // the camera itself
	Model       string   `json:"camera_model"` // what it said it is
	Known       []string `json:"known"`        // addresses it had, the last one first
	Nets        []string `json:"nets"`         // networks it was found on
	ID          string   `json:"id"`           // this computer, as the camera knows it
	Raw         bool     `json:"raw"`
	Video       bool     `json:"video"`
	Paused      bool     `json:"paused"`
	Refused     bool     `json:"refused"` // the camera didn't take the password: not tried again
	Trust       bool     `json:"trust"`   // its save setting can't be read, but they said it is right
}

// How far a file has come.
const (
	here    = "here"  // on this computer, to be sent
	sent    = "sent"  // the server has it, checked; not on this computer any more
	refused = "no"    // the server can't keep it; it stays on this computer
	given   = "given" // with an app that sends by itself: it has the file now (see `handOver`)
)

type record struct {
	Name  string    `json:"name"`
	Place string    `json:"place,omitempty"` // its file on this computer
	Size  uint64    `json:"size"`
	Taken time.Time `json:"taken"`
	State string    `json:"state"`
	Why   string    `json:"why,omitempty"`
	Aside bool      `json:"aside,omitempty"` // a RAW whose JPEG goes too
	Ref   string    `json:"ref,omitempty"`   // what that app calls it
	At    time.Time `json:"at"`              // when it came to this state
}

type store struct {
	dir    string // settings and records
	photos string // where files wait

	mu      sync.Mutex
	set     settings
	records map[string]record
	writes  int // how often something was written down
}

func openStore(dir, photos string) (*store, error) {
	s := &store{dir: dir, photos: photos, records: map[string]record{}, set: settings{Raw: true}}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	for name, into := range map[string]any{"settings.json": &s.set, "files.json": &s.records} {
		b, err := os.ReadFile(filepath.Join(dir, name))
		if errors.Is(err, os.ErrNotExist) {
			continue
		} else if err != nil {
			return nil, err
		}
		// (Not begun anew when it can't be read: everything would be copied and sent again.)
		if err := json.Unmarshal(b, into); err != nil {
			return nil, fmt.Errorf("%s can't be read: %w", name, err)
		}
	}
	if s.set.ID == "" {
		var id [16]byte
		rand.Read(id[:])
		s.set.ID = hex.EncodeToString(id[:])
		if err := s.write("settings.json", s.set); err != nil {
			return nil, err
		}
	}
	for k, r := range s.records {
		if r.Place == "" || filepath.IsAbs(r.Place) {
			continue
		}
		// (An earlier version wrote a path from where it was started, if it was given such a folder.)
		if _, err := os.Lstat(r.Place); err != nil {
			r.Place = filepath.Join(s.photos, r.Place)
			s.records[k] = r
		}
	}
	// (Stopped between writing a file down and giving it its name: it is copied again.)
	for k, r := range s.records {
		if _, err := os.Lstat(r.Place); r.State == here && errors.Is(err, os.ErrNotExist) {
			delete(s.records, k)
		}
	}
	return s, nil
}

// write replaces a file in one step, so that it is never half there.
func (s *store) write(name string, what any) error {
	b, err := json.MarshalIndent(what, "", " ")
	if err != nil {
		return err
	}
	s.writes++
	part := filepath.Join(s.dir, name+".part")
	f, err := os.OpenFile(part, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	if e := f.Close(); err == nil {
		err = e
	}
	if err != nil {
		return err
	}
	return os.Rename(part, filepath.Join(s.dir, name))
}

// writeFiles: the records, with each place as it is inside the photos' folder (an iPhone moves that
// one with every new version of the app).
func (s *store) writeFiles() error {
	out := make(map[string]record, len(s.records))
	for k, r := range s.records {
		if in, err := filepath.Rel(s.photos, r.Place); r.Place != "" && err == nil && filepath.IsLocal(in) {
			r.Place = in
		}
		out[k] = r
	}
	return s.write("files.json", out)
}

func (s *store) settings() settings {
	s.mu.Lock()
	defer s.mu.Unlock()
	c := s.set
	c.Known = append([]string(nil), c.Known...)
	c.Nets = append([]string(nil), c.Nets...)
	return c
}

func (s *store) change(f func(*settings)) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	f(&s.set)
	return s.write("settings.json", s.set)
}

func (s *store) has(key string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	_, ok := s.records[key]
	return ok
}

func (s *store) put(key string, r record) error {
	r.At = time.Now()
	s.mu.Lock()
	defer s.mu.Unlock()
	s.records[key] = r
	return s.writeFiles()
}

type keyed struct {
	Key string
	record
}

// all: every record in a state (or in any, ""), what was taken last first.
func (s *store) all(state string) []keyed {
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []keyed
	for k, r := range s.records {
		if state == "" || r.State == state {
			out = append(out, keyed{k, r})
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if !out[i].Taken.Equal(out[j].Taken) {
			return out[i].Taken.After(out[j].Taken)
		}
		return out[i].Name < out[j].Name
	})
	return out
}

// again: what the server couldn't keep, that long ago or more, is tried once more.
func (s *store) again(ago time.Duration) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	any := false
	for k, r := range s.records {
		if r.State == refused && time.Since(r.At) >= ago {
			any = true
			if r.Place == "" { // (its copy went with the app: it is copied again)
				delete(s.records, k)
				continue
			}
			r.State, r.Why = here, ""
			s.records[k] = r
		}
	}
	if !any {
		return nil
	}
	return s.writeFiles()
}

// newPlace: a free name for a file that has arrived, under the day it was taken.
func (s *store) newPlace(name string, taken time.Time) (string, error) {
	day := filepath.Join(s.photos, taken.Local().Format("2006-01-02"))
	if err := os.MkdirAll(day, 0o755); err != nil {
		return "", err
	}
	name = strings.Map(func(r rune) rune {
		if r < ' ' || strings.ContainsRune(`/\:`, r) {
			return '-'
		}
		return r
	}, strings.TrimLeft(name, "."))
	ext := filepath.Ext(name)
	stem := strings.TrimSuffix(name, ext)
	if stem == "" {
		stem = "photo"
	}
	names := map[string]bool{} // (also a name that is written down but has no file yet)
	s.mu.Lock()
	for _, r := range s.records {
		names[r.Place] = true
	}
	s.mu.Unlock()
	for n := 1; n < 10000; n++ {
		place := filepath.Join(day, stem+ext)
		if n > 1 {
			place = filepath.Join(day, fmt.Sprintf("%s (%d)%s", stem, n, ext))
		}
		if _, err := os.Lstat(place); errors.Is(err, os.ErrNotExist) && !names[place] {
			return place, nil
		}
	}
	return "", errors.New("no free name for " + name)
}

// lose forgets a file whose copy here is gone, so that it is copied from the card again.
func (s *store) lose(key string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.records, key)
	return s.writeFiles()
}
