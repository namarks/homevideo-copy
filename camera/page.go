package main

// The page of this program: http://127.0.0.1:48731/. Only this computer can
// open it. Another site open in the same browser can't: a request has to name this address as its
// host, and one that does something has to carry a number that only the page knows.

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

//go:embed page.html
var pageHTML string

type page struct {
	*collector
	key  string
	host string
}

func newPage(c *collector, host string) *page {
	var b [16]byte
	rand.Read(b[:])
	return &page{c, hex.EncodeToString(b[:]), host}
}

func (p *page) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("Cache-Control", "no-store")
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-"+p.key+
		"'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
	if r.Host != p.host {
		http.Error(w, "not here", http.StatusForbidden)
		return
	}
	switch {
	case r.Method == "GET" && r.URL.Path == "/":
		h.Set("Content-Type", "text/html; charset=utf-8")
		w.Write([]byte(strings.ReplaceAll(pageHTML, "{{KEY}}", p.key)))
	case r.Method == "GET" && r.URL.Path == "/is-it-you":
		w.Write([]byte("from-camera " + version))
	case subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Key")), []byte(p.key)) != 1:
		http.Error(w, "not from here", http.StatusForbidden)
	case r.Method == "GET" && r.URL.Path == "/state":
		p.answer(w, p.state(), nil)
	case r.Method == "POST" && r.URL.Path == "/do":
		var ask map[string]any
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&ask) != nil {
			http.Error(w, "what?", http.StatusBadRequest)
			return
		}
		got, err := p.do(r.Context(), ask)
		p.answer(w, got, err)
	default:
		http.NotFound(w, r)
	}
}

func (p *page) answer(w http.ResponseWriter, what any, err error) {
	w.Header().Set("Content-Type", "application/json")
	if err != nil {
		w.WriteHeader(http.StatusBadRequest)
		what = map[string]string{"error": err.Error()}
	} else if what == nil {
		what = map[string]bool{"ok": true}
	}
	json.NewEncoder(w).Encode(what)
}

func (p *page) state() map[string]any {
	set := p.settings()
	counts := map[string]int{}
	all := p.all("")
	recent := []map[string]any{}
	for _, r := range all {
		counts[r.State]++
		if len(recent) < 30 {
			recent = append(recent, map[string]any{"name": r.Name, "taken": r.Taken, "state": r.State, "why": r.Why})
		}
	}
	var last time.Time
	for _, r := range all {
		if r.State == sent && r.At.After(last) {
			last = r.At
		}
	}
	in, _ := p.secret.site()
	p.mu.Lock()
	defer p.mu.Unlock()
	return map[string]any{"camera": p.cam, "site": p.web, "left": p.left, "missed": p.missed, "seen": p.seen, "last": last,
		"counts": counts, "recent": recent, "paused": set.Paused, "raw": set.Raw, "video": set.Video,
		"model": set.Model, "address": set.Site, "login": set.Login, "keeper": set.Keeper, "folder": p.photos,
		"has_camera": set.Fingerprint != "", "has_site": in.Token != "" || p.web.Doing == "keychain"}
}

func (p *page) do(ctx context.Context, ask map[string]any) (any, error) {
	word := func(name string) string { s, _ := ask[name].(string); return strings.TrimSpace(s) }
	switch word("do") {
	case "site":
		base, err := siteAddress(word("site"))
		if err != nil {
			return nil, err
		}
		password, _ := ask["password"].(string)
		ctx, stop := context.WithTimeout(ctx, 30*time.Second)
		defer stop()
		token, keeper, err := newSite(base, "").signIn(ctx, word("login"), password)
		var r *refusal
		if errors.As(err, &r) && r.say != "" {
			return nil, errors.New("Your site says: " + r.say)
		} else if err != nil {
			return nil, errors.New("Your site didn't answer. Check the address and that you are online.")
		}
		if err := p.secret.setSite(signedIn{base, token}); err != nil {
			return nil, err
		}
		err = p.change(func(s *settings) { s.Site, s.Login, s.Keeper = base, word("login"), keeper })
		poke(p.webWake)
		return nil, err
	case "find":
		ctx, stop := context.WithTimeout(ctx, 40*time.Second)
		defer stop()
		nets := p.nets()
		if len(nets) == 0 {
			if runtime.GOOS == "ios" {
				return nil, errors.New("This iPhone isn't on a Wi-Fi network, and nothing is connected to its hotspot.")
			}
			return nil, errors.New("This Mac isn't on a Wi-Fi network.")
		}
		all, blocked := look(ctx, nets, p.port)
		if len(all) == 0 && blocked {
			if runtime.GOOS == "ios" {
				return nil, errors.New("This iPhone doesn't let the app look at your network yet. Allow it when it asks, or in Settings > Privacy & Security > Local Network, then try again.")
			}
			return nil, errors.New("macOS doesn't let this app look at your network. Allow it in System Settings > Privacy & Security > Local Network, then try again.")
		}
		out := []map[string]string{}
		for _, f := range all {
			out = append(out, map[string]string{"addr": f.Addr, "fingerprint": f.Fingerprint})
		}
		return map[string]any{"found": out}, nil
	case "camera":
		addr, print, user := word("addr"), word("fingerprint"), word("user")
		password, _ := ask["password"].(string)
		if user == "" || password == "" {
			return nil, errors.New("Type the user name and the password that the camera shows.")
		}
		ctx, stop := context.WithTimeout(ctx, 30*time.Second)
		defer stop()
		t, err := tunnel(ctx, addr, access{user, strings.TrimSpace(password), print})
		if errors.Is(err, errRefused) {
			return nil, errors.New("The camera didn't take that user name or password. Capital letters count. Look at them once more before you try again: after a few wrong ones the camera may stop answering.")
		} else if err != nil {
			return nil, errors.New("The camera stopped answering. Wake it up and try again.")
		}
		t.Close()
		if err := p.secret.set("camera", strings.TrimSpace(password)); err != nil {
			return nil, err
		}
		err = p.change(func(s *settings) {
			s.User, s.Fingerprint, s.Known, s.Model, s.Refused, s.Trust = user, print, []string{addr}, "", false, false
			s.Nets = foundOn(s.Nets, p.nets(), addr)
		})
		poke(p.camWake)
		return nil, err
	case "options":
		raw, _ := ask["raw"].(bool)
		video, _ := ask["video"].(bool)
		err := p.change(func(s *settings) { s.Raw, s.Video = raw, video })
		poke(p.camWake)
		return nil, err
	case "pause":
		on, _ := ask["on"].(bool)
		err := p.change(func(s *settings) { s.Paused = on })
		poke(p.camWake)
		poke(p.webWake)
		return nil, err
	case "now":
		p.mu.Lock()
		p.asked = true
		p.mu.Unlock()
		poke(p.camWake)
		poke(p.webWake)
		return nil, nil
	case "trust":
		err := p.change(func(s *settings) { s.Trust = true })
		poke(p.camWake)
		return nil, err
	case "again":
		err := p.again(0)
		poke(p.webWake)
		return nil, err
	case "folder":
		if runtime.GOOS == "darwin" {
			return nil, exec.Command("/usr/bin/open", p.photos).Run()
		}
		return nil, nil
	}
	return nil, errors.New("what?")
}

func listen() (net.Listener, string, error) {
	l, err := net.Listen("tcp", pageHost)
	return l, pageHost, err
}
