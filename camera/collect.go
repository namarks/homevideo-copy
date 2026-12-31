package main

// The work itself, in two loops that don't wait for each other: one copies what is new from the
// camera to this computer, the other sends it from here to the site. So photos can be copied where
// there is no internet (the camera's own Wi-Fi), and sent when there is.

import (
	"bytes"
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"hash/fnv"
	"io/fs"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	keepFree   = 5 << 30 // left free on this computer
	knownMost  = 6
	arriving   = ".arriving"
	retryAfter = 24 * time.Hour // what the site couldn't keep is offered again (it may have learned to)
)

var waits = struct{ look, sweep, soon, rest, busy, away time.Duration }{
	look: 20 * time.Second, sweep: 2 * time.Minute, soon: 30 * time.Second,
	rest: 5 * time.Minute, busy: time.Minute, away: 10 * time.Minute}

var photoExt = map[string]bool{".jpg": true, ".jpeg": true, ".hif": true, ".heif": true, ".heic": true}
var rawExt = map[string]bool{".arw": true}
var videoExt = map[string]bool{".mp4": true, ".mov": true}

func extOf(name string) string { return strings.ToLower(filepath.Ext(name)) }

// wanted: whether a file of the card is to be copied, and whether it is only kept beside its photo.
func wanted(f cardFile, set settings) (yes, aside bool) {
	switch ext := extOf(f.Name); {
	case photoExt[ext]:
		return true, false
	case rawExt[ext]:
		return set.Raw, slices.ContainsFunc(f.Beside, func(n string) bool { return photoExt[extOf(n)] })
	case videoExt[ext]:
		return set.Video, false
	}
	return false, false
}

// What each side is doing, for the page.
type side struct {
	Doing string `json:"doing"` // a word that the page has a sentence for
	Why   string `json:"why,omitempty"`
	Name  string `json:"name,omitempty"`
	N     int    `json:"n,omitempty"`  // the file it is at
	Of    int    `json:"of,omitempty"` // of so many
	Part  int    `json:"part"`         // percent of that file
}

type collector struct {
	*store
	secret *secrets
	port   string // the camera's (another one only in tests)
	nets   func() []netip.Prefix

	mu         sync.Mutex
	cam, web   side
	left       int // videos and RAWs on the card that aren't copied
	seen       time.Time
	swept      time.Time
	sweptOn    string
	camWake    chan struct{}
	webWake    chan struct{}
	placing    sync.Mutex // between a record and its file
	active     int
	caffeinate *exec.Cmd
	wrong      string // the user name and password that the camera refused
}

func newCollector(s *store, sec *secrets) *collector {
	return &collector{store: s, secret: sec, port: sshPort, nets: networks,
		camWake: make(chan struct{}, 1), webWake: make(chan struct{}, 1)}
}

func poke(c chan struct{}) {
	select {
	case c <- struct{}{}:
	default:
	}
}

func (c *collector) sayCam(s side) { c.mu.Lock(); c.cam = s; c.mu.Unlock() }
func (c *collector) sayWeb(s side) { c.mu.Lock(); c.web = s; c.mu.Unlock() }

// busy keeps a Mac from going to sleep by itself while something is on its way.
func (c *collector) busy(on bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if on {
		c.active++
	} else {
		c.active--
	}
	if runtime.GOOS != "darwin" {
		return
	}
	if c.active > 0 && c.caffeinate == nil {
		cmd := exec.Command("/usr/bin/caffeinate", "-i", "-w", fmt.Sprint(os.Getpid()))
		if cmd.Start() == nil {
			c.caffeinate = cmd
		}
	} else if c.active == 0 && c.caffeinate != nil {
		c.caffeinate.Process.Kill()
		go c.caffeinate.Wait()
		c.caffeinate = nil
	}
}

func wait(ctx context.Context, wake chan struct{}, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-wake:
	case <-t.C:
	}
	return true
}

// ---- from the camera -------------------------------------------------------------------

var (
	errNotFound   = errors.New("not found")
	errOnlyHere   = errors.New("photos would only go to the computer")
	errFull       = errors.New("this computer is almost full")
	errNotAllowed = errors.New("this computer doesn't let the program look at the network")
)

func (c *collector) cameraLoop(ctx context.Context) {
	quietRounds := 0
	for ctx.Err() == nil {
		set := c.settings()
		next := time.Duration(0)
		switch {
		case set.Fingerprint == "":
			c.sayCam(side{Doing: "setup"})
			next = time.Hour
		case set.Paused:
			c.sayCam(side{Doing: "paused"})
			next = time.Hour
		case c.wrong != "" && c.wrong == set.User+"\n"+c.secret.get("camera"):
			// Not tried again by itself: the camera may lock out who keeps on guessing.
			c.sayCam(side{Doing: "refused"})
			next = time.Hour
		default:
			with := set.User + "\n" + c.secret.get("camera")
			got, err := c.round(ctx, set)
			if errors.Is(err, errRefused) {
				c.wrong = with
			}
			if ctx.Err() != nil {
				return
			}
			next, quietRounds = c.after(got, err, quietRounds)
		}
		if !wait(ctx, c.camWake, next) {
			return
		}
	}
}

// after says how a visit went, and when to come again. Every visit may keep the camera awake, so
// one that has nothing new is visited less and less.
func (c *collector) after(got int, err error, quietRounds int) (time.Duration, int) {
	if err != nil && !errors.Is(err, errNotFound) {
		log.Printf("camera: %v", err)
	}
	switch {
	case err == nil:
		c.sayCam(side{Doing: "rest"})
		if got > 0 {
			return waits.soon, 0
		}
		return min(waits.soon<<min(quietRounds, 5), waits.rest), quietRounds + 1
	case errors.Is(err, errNotFound):
		c.sayCam(side{Doing: "looking"})
		return waits.look, 0
	case errors.Is(err, errRefused):
		return 0, 0 // (`cameraLoop` says so, and waits for another password)
	case errors.Is(err, errOnlyHere):
		c.sayCam(side{Doing: "onlyhere"})
		return waits.rest, 0
	case errors.Is(err, errNoCard):
		c.sayCam(side{Doing: "nocard"})
		return waits.busy, 0
	case errors.Is(err, errCardBusy):
		c.sayCam(side{Doing: "cardbusy"})
		return waits.busy, 0
	case errors.Is(err, errFull), errors.Is(err, syscall.ENOSPC):
		c.sayCam(side{Doing: "full"})
		return waits.rest, 0
	case errors.Is(err, errNotAllowed):
		c.sayCam(side{Doing: "notallowed"})
		return waits.sweep, 0
	}
	c.sayCam(side{Doing: "trouble", Why: err.Error()})
	return waits.busy, 0
}

// reach signs in to the camera wherever it is on this network.
func (c *collector) reach(ctx context.Context, set settings) (dialer, func(), error) {
	nets := c.nets()
	a := access{set.User, c.secret.get("camera"), set.Fingerprint}
	try := func(addr string) (dialer, func(), error) {
		t, err := tunnel(ctx, addr, a)
		if err != nil {
			return nil, nil, err
		}
		c.change(func(s *settings) {
			s.Known = append([]string{addr}, slices.DeleteFunc(s.Known, func(k string) bool { return k == addr })...)
			s.Known = s.Known[:min(len(s.Known), knownMost)]
		})
		c.mu.Lock()
		c.seen = time.Now()
		c.mu.Unlock()
		return through(t), func() { t.Close() }, nil
	}
	for _, addr := range set.Known {
		host, _, _ := net.SplitHostPort(addr)
		ip, err := netip.ParseAddr(host)
		if err != nil || !slices.ContainsFunc(nets, func(p netip.Prefix) bool { return p.Contains(ip) }) {
			continue
		}
		if d, done, err := try(addr); err == nil || errors.Is(err, errRefused) {
			return d, done, err
		}
	}
	// The whole network is asked when it is another one than before, and now and then.
	on := fmt.Sprint(nets)
	c.mu.Lock()
	due := on != c.sweptOn || time.Since(c.swept) >= waits.sweep
	if due {
		c.swept, c.sweptOn = time.Now(), on
	}
	c.mu.Unlock()
	if !due || len(nets) == 0 {
		return nil, nil, errNotFound
	}
	all, blocked := look(ctx, nets, c.port)
	for _, f := range all {
		if f.Fingerprint == set.Fingerprint {
			return try(f.Addr)
		}
	}
	if blocked {
		return nil, nil, errNotAllowed
	}
	return nil, nil, errNotFound
}

// round is one visit: everything new on the card is here afterwards. How many files that were.
func (c *collector) round(ctx context.Context, set settings) (got int, err error) {
	dial, done, err := c.reach(ctx, set)
	if err != nil {
		return 0, err
	}
	defer done()
	var id [16]byte
	hex.Decode(id[:], []byte(set.ID))
	cam, err := openCamera(ctx, dial, id, 30*time.Second)
	if err != nil {
		return 0, err
	}
	defer cam.Close()
	if cam.Model != set.Model {
		c.change(func(s *settings) { s.Model = cam.Model })
	}
	if only, err := cam.OnlyToComputer(ctx); err != nil && cam.broken != nil {
		return 0, err
	} else if only {
		return 0, errOnlyHere
	}
	files, err := cam.Files(ctx)
	if err != nil {
		return 0, err
	}
	var todo []cardFile
	left := 0
	for _, f := range files {
		if c.has(f.Key()) {
			continue
		}
		if yes, _ := wanted(f, set); yes && f.Size > 0 {
			todo = append(todo, f)
		} else if rawExt[extOf(f.Name)] || videoExt[extOf(f.Name)] {
			left++
		}
	}
	c.mu.Lock()
	c.left = left
	c.mu.Unlock()
	if len(todo) == 0 {
		return 0, nil
	}
	c.busy(true)
	defer c.busy(false)
	slices.Reverse(todo) // (what was taken last is what someone waits for)
	for i, f := range todo {
		if c.settings().Paused {
			return got, nil
		}
		say := side{Doing: "copying", Name: f.Name, N: i + 1, Of: len(todo)}
		c.sayCam(say)
		_, aside := wanted(f, set)
		if err := c.fetch(ctx, cam, f, aside, func(at uint64) {
			say.Part = int(100 * at / f.Size)
			c.sayCam(say)
		}); err != nil {
			return got, err
		}
		got++
		poke(c.webWake)
	}
	return got, nil
}

func freeOn(dir string) uint64 {
	var s syscall.Statfs_t
	if syscall.Statfs(dir, &s) != nil {
		return 0
	}
	return uint64(s.Bavail) * uint64(s.Bsize)
}

// looksLike: whether a file begins as one of its kind does. (The camera gives no sums.)
func looksLike(name string, head []byte) bool {
	switch ext := extOf(name); {
	case ext == ".jpg" || ext == ".jpeg":
		return bytes.HasPrefix(head, []byte{0xFF, 0xD8, 0xFF})
	case rawExt[ext]:
		return bytes.HasPrefix(head, []byte("II*\x00")) || bytes.HasPrefix(head, []byte("MM\x00*"))
	}
	return len(head) > 8 && string(head[4:8]) == "ftyp"
}

// fetch copies one file. What has arrived is kept when the camera goes away in between.
func (c *collector) fetch(ctx context.Context, cam *camera, f cardFile, aside bool, progress func(uint64)) error {
	dir := filepath.Join(c.photos, arriving)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	name := fnv.New64a()
	name.Write([]byte(f.Key()))
	part := filepath.Join(dir, fmt.Sprintf("%016x", name.Sum64()))
	out, err := os.OpenFile(part, os.O_CREATE|os.O_RDWR, 0o644)
	if err != nil {
		return err
	}
	defer out.Close()
	info, err := out.Stat()
	if err != nil {
		return err
	}
	at := min(uint64(info.Size()), f.Size) / partSize * partSize
	if f.Size-at+keepFree > freeOn(c.photos) {
		return errFull
	}
	if err := out.Truncate(int64(at)); err != nil {
		return err
	}
	for at < f.Size {
		b, err := cam.Part(ctx, f, at)
		if err != nil {
			return err
		}
		if at == 0 && !looksLike(f.Name, b) {
			return fmt.Errorf("%s didn't arrive as it should", f.Name)
		}
		if _, err := out.WriteAt(b, int64(at)); err != nil {
			return err
		}
		at += uint64(len(b))
		progress(at)
	}
	if err := out.Sync(); err != nil {
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	if err := os.Chtimes(part, f.Taken, f.Taken); err != nil {
		return err
	}
	c.placing.Lock()
	defer c.placing.Unlock()
	place, err := c.newPlace(f.Name, f.Taken)
	if err != nil {
		return err
	}
	// (Written down first: stopped in between, `sendNext` finds no file and it is copied again.)
	if err := c.put(f.Key(), record{Name: f.Name, Place: place, Size: f.Size, Taken: f.Taken, State: here, Aside: aside}); err != nil {
		return err
	}
	return os.Rename(part, place)
}

// ---- to the site -----------------------------------------------------------------------

func (c *collector) siteLoop(ctx context.Context) {
	fails := 0
	offered := time.Now()
	for ctx.Err() == nil {
		if time.Since(offered) > retryAfter {
			offered = time.Now()
			c.again()
		}
		set := c.settings()
		next := time.Hour
		token := c.secret.get("site")
		switch {
		case set.Site == "" || token == "":
			c.sayWeb(side{Doing: "setup"})
		case set.Paused:
			c.sayWeb(side{Doing: "paused"})
		default:
			err := c.sendAll(ctx, newSite(set.Site, token))
			if ctx.Err() != nil {
				return
			}
			if err != nil {
				log.Printf("site: %v", err)
			}
			switch {
			case err == nil:
				fails = 0
				c.sayWeb(side{Doing: "rest"})
			case errors.Is(err, errSignIn):
				c.sayWeb(side{Doing: "signin"})
			case status(err) == http.StatusInsufficientStorage:
				c.sayWeb(side{Doing: "noroom"})
				next = waits.away
			case status(err) == http.StatusNotFound:
				c.sayWeb(side{Doing: "maynot"})
				next = waits.away
			default:
				c.sayWeb(side{Doing: "offline"})
				next = min(waits.look<<min(fails, 5), waits.away)
				fails++
			}
		}
		if !wait(ctx, c.webWake, next) {
			return
		}
	}
}

func (c *collector) sendAll(ctx context.Context, to *site) error {
	done := 0
	for {
		todo := c.all(here)
		if len(todo) == 0 || c.settings().Paused {
			return nil
		}
		one := todo[0]
		c.placing.Lock()
		_, err := os.Stat(one.Place)
		if errors.Is(err, fs.ErrNotExist) {
			err = c.lose(one.Key)
			c.placing.Unlock()
			if err != nil {
				return err
			}
			continue
		}
		c.placing.Unlock()
		if err != nil {
			return err
		}
		say := side{Doing: "sending", Name: one.Name, N: done + 1, Of: done + len(todo)}
		c.sayWeb(say)
		c.busy(true)
		err = to.send(ctx, one.Place, one.Name, one.Aside, func(at int64) {
			say.Part = int(100 * uint64(at) / max(one.Size, 1))
			c.sayWeb(say)
		})
		c.busy(false)
		r := one.record
		switch status(err) {
		case http.StatusUnsupportedMediaType, http.StatusBadRequest, http.StatusRequestEntityTooLarge:
			r.State, r.Why = refused, err.Error()
			if err := c.put(one.Key, r); err != nil {
				return err
			}
			continue
		}
		if err != nil {
			return err
		}
		r.State, r.Place = sent, ""
		if err := c.put(one.Key, r); err != nil {
			return err
		}
		// Only now, with the site having read it back whole, does the copy here go.
		if err := os.Remove(one.Place); err != nil {
			log.Printf("%s stays here: %v", one.Name, err)
		}
		os.Remove(filepath.Dir(one.Place)) // (only when it is empty)
		done++
	}
}
