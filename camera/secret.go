package main

// The two secrets: the camera's password, and what this computer is signed in to the site with. On
// a Mac they are in the login keychain; elsewhere in a file that only this user can read.

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
)

type secrets struct {
	mu   sync.Mutex
	file string
	mac  bool
	kept map[string]string // what was read, so that the keychain isn't asked each time
}

func openSecrets(dir string) *secrets {
	return &secrets{file: filepath.Join(dir, "secrets.json"), mac: runtime.GOOS == "darwin", kept: map[string]string{}}
}

const service = "From Camera"

func (s *secrets) get(name string) string {
	s.mu.Lock()
	defer s.mu.Unlock()
	if v, ok := s.kept[name]; ok {
		return v
	}
	if !s.mac {
		return s.read()[name]
	}
	out, err := exec.Command("/usr/bin/security", "find-generic-password", "-s", service, "-a", name, "-w").Output()
	if err != nil {
		return ""
	}
	v, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(out)))
	if err != nil {
		return ""
	}
	s.kept[name] = string(v)
	return string(v)
}

func (s *secrets) set(name, value string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.mac {
		// (Through its input, where no other program can see it, as it could in the arguments.)
		cmd := exec.Command("/usr/bin/security", "-i")
		cmd.Stdin = strings.NewReader(fmt.Sprintf("add-generic-password -U -s \"%s\" -a \"%s\" -w \"%s\"\n",
			service, name, base64.StdEncoding.EncodeToString([]byte(value))))
		if out, err := cmd.CombinedOutput(); err != nil || strings.Contains(string(out), "returned") {
			return errors.New("the keychain didn't take the password")
		}
	} else {
		all := s.read()
		all[name] = value
		b, _ := json.Marshal(all)
		if err := os.WriteFile(s.file, b, 0o600); err != nil {
			return err
		}
	}
	s.kept[name] = value
	return nil
}

func (s *secrets) read() map[string]string {
	all := map[string]string{}
	if b, err := os.ReadFile(s.file); err == nil {
		json.Unmarshal(b, &all)
	}
	return all
}
