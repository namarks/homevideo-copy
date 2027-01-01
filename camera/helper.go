package main

// The same work for an app that has its own screens and its own sign-in (Blooper for the Mac).
// The app starts `from-camera helper`, and the two talk in lines of JSON: the app asks on the
// input, and hears answers and how things stand on the output. Nothing listens on the network,
// nothing is asked of the keychain (the app hands over both secrets, which are only kept in
// memory), and the work ends when the input does, so it never outlives the app.

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"syscall"
	"time"
)

const tell = 400 * time.Millisecond

// Given by the app at the start.
type beginning struct {
	Dir      string `json:"dir"`    // for the settings and records of this login
	Photos   string `json:"photos"` // where files wait
	Password string `json:"password"`
	// The app sends by itself: this only copies, and hands over what it has (see `handOver`).
	Collect bool   `json:"collect"`
	Free    uint64 `json:"free"` // bytes to leave free here, if not as usual
	Log     string `json:"log"`  // a file for what goes wrong, where an app can't catch it itself
	session
}

type session struct {
	Site  string `json:"site"`
	Token string `json:"token"`
	Login string `json:"login"`
}

func (s session) give(c *collector) error {
	base, err := siteAddress(s.Site)
	if err != nil {
		return err
	}
	if err := c.secret.setSite(signedIn{base, s.Token}); err != nil {
		return err
	}
	poke(c.webWake)
	set := c.settings()
	if set.Site == base && set.Login == s.Login {
		return nil
	}
	return c.change(func(set *settings) { set.Site, set.Login, set.Keeper = base, s.Login, nil })
}

// helper works until the input ends. ready is for the tests: it may change what was given.
func helper(in io.Reader, out io.Writer, ready func(*collector)) error {
	lines := bufio.NewReader(in)
	first, err := lines.ReadBytes('\n')
	if err != nil {
		return errors.New("nothing was asked")
	}
	var b beginning
	if err := json.Unmarshal(first, &b); err != nil || b.Dir == "" || b.Photos == "" {
		return errors.New("the first line has to say where to keep things")
	}
	if err := os.MkdirAll(b.Dir, 0o700); err != nil {
		return err
	}
	if err := os.MkdirAll(b.Photos, 0o755); err != nil {
		return err
	}
	if b.Log != "" {
		if info, err := os.Stat(b.Log); err == nil && info.Size() > 1<<20 {
			os.Remove(b.Log)
		}
		if f, err := os.OpenFile(b.Log, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
			defer f.Close()
			log.SetOutput(f)
			defer log.SetOutput(os.Stderr)
		}
	}
	alone, err := os.OpenFile(filepath.Join(b.Dir, "lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return err
	}
	defer alone.Close()
	if err := syscall.Flock(int(alone.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return errors.New("another one is at work already")
	}
	s, err := openStore(b.Dir, b.Photos)
	if err != nil {
		return err
	}
	c := newCollector(s, &secrets{given: true, kept: map[string]string{}})
	c.secret.set("camera", b.Password)
	if b.Free > 0 {
		c.keepFree = b.Free
	}
	if !b.Collect {
		if err := b.session.give(c); err != nil {
			return err
		}
	}
	if ready == nil {
		ready = func(*collector) {}
	}
	ready(c)

	var saying sync.Mutex
	say := func(what map[string]any) {
		line, err := json.Marshal(what)
		if err != nil {
			log.Print(err)
			return
		}
		saying.Lock()
		defer saying.Unlock()
		out.Write(append(line, '\n'))
	}
	ctx, stop := context.WithCancel(context.Background())
	var work sync.WaitGroup
	loops := []func(context.Context){c.cameraLoop, func(ctx context.Context) { c.report(ctx, say) }}
	if !b.Collect {
		loops = append(loops, c.siteLoop)
	}
	for _, loop := range loops {
		work.Add(1)
		go func() { defer work.Done(); loop(ctx) }()
	}
	p := &page{collector: c}
	for {
		line, err := lines.ReadBytes('\n')
		if err != nil {
			break
		}
		var ask map[string]any
		if json.Unmarshal(line, &ask) != nil {
			continue
		}
		answer := func() {
			var got any
			var err error
			switch ask["do"] {
			case "waiting", "given", "sent", "refused", "lost":
				if !b.Collect {
					err = errors.New("the sending isn't done by the app")
				} else {
					got, err = c.handOver(ask)
				}
			case "session":
				var s session
				if err = json.Unmarshal(line, &s); err == nil {
					err = s.give(c)
				}
				ready(c)
			default:
				got, err = p.do(ctx, ask)
			}
			answer := map[string]any{"n": ask["n"]}
			if more, ok := got.(map[string]any); ok {
				maps.Copy(answer, more)
			}
			if err != nil {
				answer["error"] = err.Error()
			}
			say(answer)
		}
		// One after the other, so that the last word counts: a sign-out after a new session.
		// Only what asks the camera takes a while, and nothing should have to wait for it.
		if ask["do"] != "find" && ask["do"] != "camera" {
			answer()
			continue
		}
		work.Add(1)
		go func() { defer work.Done(); answer() }()
	}
	// The app is gone. The camera is left as it should be, if it still answers.
	stop()
	over := make(chan struct{})
	go func() { work.Wait(); close(over) }()
	select {
	case <-over:
	case <-time.After(3 * time.Second):
	}
	return nil
}

// handOver is for an app that sends by itself.
//
//	waiting  the files to send, what was taken last first, and those that the app has (with its "ref")
//	given    the app has taken the file over, and calls it "ref"
//	sent     the server has read it back whole; a copy that is still here goes
//	refused  the server won't get it, "why"; not copied again until somebody wants that
//	lost     the app doesn't have it any more, or it is gone here: it is copied again
func (c *collector) handOver(ask map[string]any) (any, error) {
	word := func(name string) string { s, _ := ask[name].(string); return s }
	if ask["do"] == "waiting" {
		files := []map[string]any{}
		for _, one := range append(c.all(here), c.all(given)...) {
			files = append(files, map[string]any{"key": one.Key, "name": one.Name, "place": one.Place, "size": one.Size,
				"taken": one.Taken.Unix(), "aside": one.Aside, "ref": one.Ref})
		}
		return map[string]any{"files": files}, nil
	}
	all := c.all("")
	i := slices.IndexFunc(all, func(k keyed) bool { return k.Key == word("key") })
	if i < 0 {
		return nil, errors.New("no such file")
	}
	one := all[i]
	if one.State != here && one.State != given { // (said twice)
		return nil, nil
	}
	switch ask["do"] {
	case "given":
		one.State, one.Place, one.Ref = given, "", word("ref")
		return nil, c.put(one.Key, one.record)
	case "sent":
		return nil, c.isSent(one, "")
	case "refused":
		one.State, one.Why, one.Ref = refused, word("why"), ""
		return nil, c.put(one.Key, one.record)
	}
	if one.State == given {
		return nil, c.lose(one.Key)
	}
	_, err := c.gone(one)
	return nil, err
}

// report says how things stand, whenever that has changed.
func (c *collector) report(ctx context.Context, say func(map[string]any)) {
	p := &page{collector: c}
	before := ""
	for {
		c.store.mu.Lock()
		now := fmt.Sprint(c.store.writes)
		c.store.mu.Unlock()
		c.mu.Lock()
		now += fmt.Sprint(c.cam, c.web, c.left, c.missed, c.seen.Unix())
		c.mu.Unlock()
		if now != before {
			before = now
			st := p.state()
			for _, name := range []string{"seen", "last"} {
				if t := st[name].(time.Time); t.IsZero() {
					delete(st, name)
				} else {
					st[name] = t.Unix()
				}
			}
			for _, r := range st["recent"].([]map[string]any) {
				r["taken"] = r["taken"].(time.Time).Unix()
			}
			say(map[string]any{"state": st})
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(tell):
		}
	}
}
