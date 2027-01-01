package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// An app that talks to the helper.
type app struct {
	t     *testing.T
	in    io.WriteCloser
	lines chan map[string]any
	over  chan error
}

func startHelper(t *testing.T, s *setup, first map[string]any) *app {
	t.Helper()
	inR, inW := io.Pipe()
	outR, outW := io.Pipe()
	a := &app{t, inW, make(chan map[string]any, 1000), make(chan error, 1)}
	go func() {
		a.over <- helper(inR, outW, func(c *collector) { c.nets, c.port = s.nets, s.port })
		outW.Close()
	}()
	go func() {
		scan := bufio.NewScanner(outR)
		scan.Buffer(nil, 1<<20)
		for scan.Scan() {
			var m map[string]any
			if err := json.Unmarshal(scan.Bytes(), &m); err != nil {
				t.Errorf("not JSON: %s", scan.Text())
			}
			a.lines <- m
		}
		close(a.lines)
	}()
	t.Cleanup(func() { inW.Close() })
	a.say(first)
	return a
}

func (a *app) say(what map[string]any) {
	b, _ := json.Marshal(what)
	a.in.Write(append(b, '\n'))
}

func (a *app) until(what string, ok func(map[string]any) bool) map[string]any {
	a.t.Helper()
	late := time.After(20 * time.Second)
	for {
		select {
		case m, open := <-a.lines:
			if !open {
				a.t.Fatalf("it ended before: %s", what)
			}
			if ok(m) {
				return m
			}
		case <-late:
			a.t.Fatalf("never: %s", what)
		}
	}
}

func (a *app) ask(n int, what map[string]any) map[string]any {
	a.t.Helper()
	what["n"] = n
	a.say(what)
	return a.until(fmt.Sprint(what["do"]), func(m map[string]any) bool { return m["n"] == float64(n) })
}

func doing(m map[string]any, side string) string {
	st, _ := m["state"].(map[string]any)
	one, _ := st[side].(map[string]any)
	word, _ := one["doing"].(string)
	return word
}

func (a *app) end() {
	a.t.Helper()
	a.in.Close()
	select {
	case err := <-a.over:
		if err != nil {
			a.t.Fatal(err)
		}
	case <-time.After(10 * time.Second):
		a.t.Fatal("it outlives the app")
	}
}

func TestHelperForAnApp(t *testing.T) {
	s := start(t)
	s.cam.add(shot(0, made("DSC00001.JPG", 2_000_000)), shot(1, made("DSC00002.JPG", 30_000)))
	dir, photos := filepath.Join(t.TempDir(), "login"), filepath.Join(t.TempDir(), "photos")
	first := map[string]any{"dir": dir, "photos": photos, "password": "", "site": s.site.URL, "token": "token", "login": "someone"}
	a := startHelper(t, s, first)
	m := a.until("nothing set up", func(m map[string]any) bool { return doing(m, "camera") == "setup" })
	if m["state"].(map[string]any)["has_camera"] != false {
		t.Fatal(m)
	}
	found := a.ask(1, map[string]any{"do": "find"})["found"].([]any)
	if len(found) != 1 {
		t.Fatal(found)
	}
	one := found[0].(map[string]any)
	if one["fingerprint"] != s.cam.print {
		t.Fatal(one)
	}
	join := map[string]any{"do": "camera", "addr": one["addr"], "fingerprint": one["fingerprint"], "user": "cam", "password": "wrong"}
	if got := a.ask(2, join); !strings.Contains(fmt.Sprint(got["error"]), "didn't take") {
		t.Fatal(got)
	}
	join["password"] = s.cam.password
	if got := a.ask(3, join); got["error"] != nil {
		t.Fatal(got)
	}
	m = a.until("both sent", func(m map[string]any) bool {
		st, _ := m["state"].(map[string]any)
		counts, _ := st["counts"].(map[string]any)
		return counts["sent"] == float64(2) && doing(m, "site") == "rest"
	})
	if last, _ := m["state"].(map[string]any)["last"].(float64); last < 1e9 {
		t.Fatal(m)
	}
	a.end()

	// Nothing secret is in its files.
	for _, name := range []string{"settings.json", "files.json"} {
		b, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil || strings.Contains(string(b), s.cam.password) || strings.Contains(string(b), `"token"`) {
			t.Fatal(name, err)
		}
	}

	// Started again, it knows the camera and what it has; signed out on the site, photos wait here.
	s.cam.add(shot(2, made("DSC00003.JPG", 40_000)))
	first["password"], first["token"] = s.cam.password, ""
	a = startHelper(t, s, first)
	a.until("the third is here", func(m map[string]any) bool {
		st, _ := m["state"].(map[string]any)
		counts, _ := st["counts"].(map[string]any)
		return counts["here"] == float64(1) && doing(m, "site") == "setup"
	})
	if got := a.ask(1, map[string]any{"do": "session", "site": s.site.URL, "token": "token", "login": "someone"}); got["error"] != nil {
		t.Fatal(got)
	}
	a.until("sent", func(m map[string]any) bool {
		st, _ := m["state"].(map[string]any)
		counts, _ := st["counts"].(map[string]any)
		return counts["sent"] == float64(3)
	})

	// What is said last counts: signed in and out at once, they are signed out.
	for range 5 {
		a.say(map[string]any{"do": "session", "site": s.site.URL, "token": "token", "login": "someone"})
		a.say(map[string]any{"do": "session", "site": s.site.URL, "token": "", "login": "someone"})
		a.say(map[string]any{"do": "pause", "on": true})
		a.ask(1, map[string]any{"do": "pause", "on": false})
		m := a.until("how it stands", func(m map[string]any) bool { return m["state"] != nil })["state"].(map[string]any)
		if m["paused"] != false || m["has_site"] != false {
			t.Fatal(m)
		}
	}

	// Only one at a time works on the same things.
	b, _ := json.Marshal(first)
	if err := helper(strings.NewReader(string(b)+"\n"), io.Discard, nil); err == nil || !strings.Contains(err.Error(), "another") {
		t.Fatal(err)
	}
	a.end()
}

// An app that sends by itself: the helper copies, and hands over what it has.
func TestHelperOnlyCopies(t *testing.T) {
	s := start(t)
	s.cam.add(shot(0, made("DSC00001.JPG", 2000)), shot(1, made("DSC00002.JPG", 3000), made("DSC00002.ARW", 9000)), shot(2, made("DSC00003.JPG", 4000)))
	first := map[string]any{"dir": filepath.Join(t.TempDir(), "login"), "photos": filepath.Join(t.TempDir(), "photos"),
		"password": s.cam.password, "collect": true, "free": 1 << 20, "log": filepath.Join(t.TempDir(), "log.txt")}
	a := startHelper(t, s, first)
	one := a.ask(1, map[string]any{"do": "find"})["found"].([]any)[0].(map[string]any)
	a.ask(2, map[string]any{"do": "camera", "addr": one["addr"], "fingerprint": one["fingerprint"], "user": "cam", "password": s.cam.password})
	count := func(state string, n int) {
		t.Helper()
		a.until(fmt.Sprint(n, state), func(m map[string]any) bool {
			st, _ := m["state"].(map[string]any)
			counts, _ := st["counts"].(map[string]any)
			got, _ := counts[state].(float64)
			return m["state"] != nil && int(got) == n
		})
	}
	count(here, 4)
	files := a.ask(3, map[string]any{"do": "waiting"})["files"].([]any)
	if len(files) != 4 {
		t.Fatal(files)
	}
	for i, f := range files {
		f := f.(map[string]any)
		info, err := os.Stat(f["place"].(string))
		if err != nil || float64(info.Size()) != f["size"] || f["taken"].(float64) < 1e9 || f["aside"] != (f["name"] == "DSC00002.ARW") {
			t.Fatal(f, err)
		}
		say := map[string]any{"do": "sent", "key": f["key"]}
		if i == 3 {
			say = map[string]any{"do": "refused", "key": f["key"], "why": "too odd"}
		}
		if got := a.ask(10+i, say); got["error"] != nil {
			t.Fatal(got)
		}
		if _, err := os.Stat(f["place"].(string)); (err == nil) != (i == 3) {
			t.Error("the copy of", f["name"], "after", say["do"], err)
		}
	}
	if left := a.ask(4, map[string]any{"do": "waiting"})["files"].([]any); len(left) != 0 {
		t.Error("still waiting:", left)
	}
	if got := a.ask(5, map[string]any{"do": "sent", "key": "made up"}); got["error"] == nil {
		t.Error("a file that isn't there was sent")
	}
	// Refused ones can be offered again; one whose copy is gone is copied again.
	a.ask(6, map[string]any{"do": "again"})
	back := a.ask(7, map[string]any{"do": "waiting"})["files"].([]any)
	if len(back) != 1 {
		t.Fatal(back)
	}
	gone := back[0].(map[string]any)
	os.Remove(gone["place"].(string))
	a.ask(8, map[string]any{"do": "lost", "key": gone["key"]})
	count(here, 0)
	a.say(map[string]any{"do": "now"})
	count(here, 1)

	// An app that takes files over moves them away, and says later what became of them.
	take := func(n int, ref string) map[string]any {
		t.Helper()
		f := a.ask(n, map[string]any{"do": "waiting"})["files"].([]any)[0].(map[string]any)
		os.Remove(f["place"].(string))
		a.ask(n+1, map[string]any{"do": "given", "key": f["key"], "ref": ref})
		return f
	}
	f := take(20, "one")
	a.end()
	a = startHelper(t, s, first) // (also after a restart it isn't copied again)
	count(given, 1)
	if got := a.ask(22, map[string]any{"do": "waiting"})["files"].([]any); len(got) != 1 || got[0].(map[string]any)["ref"] != "one" {
		t.Fatal(got)
	}
	a.ask(23, map[string]any{"do": "lost", "key": f["key"]})
	a.say(map[string]any{"do": "now"})
	count(here, 1)
	take(30, "two")
	a.ask(32, map[string]any{"do": "refused", "key": f["key"], "why": "taken out"})
	count(refused, 1)
	a.ask(33, map[string]any{"do": "again"})
	a.say(map[string]any{"do": "now"})
	count(here, 1)
	take(40, "three")
	a.ask(42, map[string]any{"do": "sent", "key": f["key"]})
	count(sent, 4)
	a.end()
	if len(s.site.kept) != 0 {
		t.Error("it sent something by itself")
	}
}

func TestHelperSendsNowhereElse(t *testing.T) {
	dir := t.TempDir()
	for _, site := range []string{"http://media.example.com", "", "ftp://x"} {
		b, _ := json.Marshal(map[string]any{"dir": dir, "photos": dir, "site": site, "token": "t", "login": "l"})
		if err := helper(strings.NewReader(string(b)+"\n"), io.Discard, nil); err == nil {
			t.Errorf("%q was taken", site)
		}
	}
}

// To try an app's screens by hand, with a camera and a site that aren't: build this test
// (`go test -c`), and let the app start, in place of from-camera,
// `FROM_CAMERA_SHOW=notes.txt from-camera.test -test.run TestShowHelper`. The notes say what to
// type. Whatever site the app names, the photos go to the pretend one.
func TestShowHelper(t *testing.T) {
	notes := os.Getenv("FROM_CAMERA_SHOW")
	if notes == "" {
		t.Skip("only by hand")
	}
	skipOwn = false
	s := start(t)
	for i := range 6 {
		s.cam.add(shot(i, made(fmt.Sprintf("DSC%05d.JPG", i+1), 2_000_000+i)))
	}
	s.cam.add(shot(7, made("DSC00007.JPG", 900_000), made("DSC00007.ARW", 2_500_000)), shot(9, made("C0001.MP4", 9000)))
	os.WriteFile(notes, []byte("user: cam\npassword: "+s.cam.password+"\nfingerprint: "+s.cam.print+"\n"), 0o600)
	err := helper(os.Stdin, os.Stdout, func(c *collector) {
		c.nets, c.port = s.nets, s.port
		c.secret.setSite(signedIn{s.site.URL, "token"})
	})
	if err != nil {
		t.Fatal(err)
	}
}
