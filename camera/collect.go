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
	knownMost  = 6
	arriving   = ".arriving"
	retryAfter = 24 * time.Hour // what the site couldn't keep is offered again (it may have learned to)
	leftOver   = 30 * 24 * time.Hour
)

var waits = struct{ look, sweep, soon, rest, busy, away, silence, bad time.Duration }{
	look: 20 * time.Second, sweep: 10 * time.Minute, soon: 30 * time.Second,
	rest: 5 * time.Minute, busy: time.Minute, away: 10 * time.Minute, silence: 30 * time.Second, bad: time.Hour}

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
	missed     int // shots that the camera counts but didn't list
	seen       time.Time
	swept      time.Time
	sweptOn    string
	asked      bool   // somebody wants the whole network to be looked through
	keepFree   uint64 // left free on this computer
	camWake    chan struct{}
	webWake    chan struct{}
	placing    sync.Mutex // between a record and its file
	active     int
	caffeinate *exec.Cmd
	bad        map[string]time.Time // files of the card that didn't arrive as they should
}

func newCollector(s *store, sec *secrets) *collector {
	return &collector{store: s, secret: sec, port: sshPort, nets: networks, keepFree: 5 << 30, bad: map[string]time.Time{},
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
	errNewNet     = errors.New("a network where the camera wasn't found before")
	errOnlyHere   = errors.New("photos would only go to the computer")
	errFull       = errors.New("this computer is almost full")
	errCantTell   = errors.New("the camera's save setting can't be read")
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
		case set.Refused:
			// Not tried again by itself: the camera may lock out who keeps on guessing.
			c.sayCam(side{Doing: "refused"})
			next = time.Hour
		default:
			got, err := c.round(ctx, set)
			if errors.Is(err, errRefused) {
				c.change(func(s *settings) { s.Refused = s.User == set.User && s.Fingerprint == set.Fingerprint })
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
	if err != nil && !errors.Is(err, errNotFound) && !errors.Is(err, errNewNet) {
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
	case errors.Is(err, errNewNet):
		c.sayCam(side{Doing: "newnet"})
		return waits.look, 0
	case errors.Is(err, errRefused):
		return 0, 0 // (`cameraLoop` says so, and waits for another password)
	case errors.Is(err, errOnlyHere):
		c.sayCam(side{Doing: "onlyhere"})
		return waits.rest, 0
	case errors.Is(err, errCantTell):
		c.sayCam(side{Doing: "canttell"})
		return waits.rest, 0
	case errors.Is(err, errKeychain):
		c.sayCam(side{Doing: "keychain"})
		return waits.busy, 0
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
	password, err := c.secret.get("camera")
	if err != nil || password == "" {
		return nil, nil, errKeychain
	}
	a := access{set.User, password, set.Fingerprint}
	try := func(addr string) (dialer, func(), error) {
		t, err := tunnel(ctx, addr, a)
		if err != nil {
			return nil, nil, err
		}
		c.change(func(s *settings) {
			s.Known = append([]string{addr}, slices.DeleteFunc(s.Known, func(k string) bool { return k == addr })...)
			s.Known = s.Known[:min(len(s.Known), knownMost)]
			s.Nets = foundOn(s.Nets, nets, addr)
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
	// The whole network is asked only where the camera was found before, now and then, and when
	// somebody wants it: at work or in a hotel nobody likes a computer that tries every door.
	on := fmt.Sprint(nets)
	known := slices.DeleteFunc(slices.Clone(nets), func(p netip.Prefix) bool { return !slices.Contains(set.Nets, p.Masked().String()) })
	before := len(known) > 0
	c.mu.Lock()
	asked := c.asked
	due := asked || before && (on != c.sweptOn || time.Since(c.swept) >= waits.sweep)
	if due {
		c.swept, c.sweptOn, c.asked = time.Now(), on, false
	}
	c.mu.Unlock()
	if !before && !asked && len(nets) > 0 {
		return nil, nil, errNewNet
	}
	if !due || len(nets) == 0 {
		return nil, nil, errNotFound
	}
	if !asked { // (it may be on two networks at once, and know one)
		nets = known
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

// foundOn adds the network that addr is on to those where the camera was found.
func foundOn(known []string, nets []netip.Prefix, addr string) []string {
	host, _, _ := net.SplitHostPort(addr)
	ip, err := netip.ParseAddr(host)
	if err != nil {
		return known
	}
	for _, p := range nets {
		if name := p.Masked().String(); p.Contains(ip) && !slices.Contains(known, name) {
			known = append([]string{name}, known...)
		}
	}
	return known[:min(len(known), 20)]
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
	cam, err := openCamera(ctx, dial, done, id, waits.silence)
	if err != nil {
		return 0, err
	}
	defer cam.Close()
	if cam.Model != set.Model {
		c.change(func(s *settings) { s.Model = cam.Model })
	}
	if err := c.mayStay(ctx, cam); err != nil {
		return 0, err
	}
	files, missed, err := cam.Files(ctx)
	if err != nil {
		return 0, err
	}
	if missed > 0 {
		log.Printf("camera: it counts %d more than it lists", missed)
	}
	var todo []cardFile
	left := 0
	for _, f := range files {
		if c.has(f.Key()) || time.Since(c.bad[f.Key()]) < waits.bad {
			continue
		}
		if yes, _ := wanted(f, set); yes && f.Size > 0 {
			todo = append(todo, f)
		} else if rawExt[extOf(f.Name)] || videoExt[extOf(f.Name)] {
			left++
		}
	}
	c.mu.Lock()
	c.left, c.missed = left, missed
	c.mu.Unlock()
	if len(todo) == 0 {
		return 0, nil
	}
	c.busy(true)
	defer c.busy(false)
	slices.Reverse(todo) // (what was taken last is what someone waits for)
	c.clearArriving()
	var wrong error // with one file, which is no reason not to copy the others
	for i, f := range todo {
		if c.settings().Paused {
			return got, nil
		}
		if i > 0 {
			if err := c.mayStay(ctx, cam); err != nil {
				return got, err
			}
		}
		say := side{Doing: "copying", Name: f.Name, N: i + 1, Of: len(todo)}
		c.sayCam(say)
		_, aside := wanted(f, set)
		if err := c.fetch(ctx, cam, f, aside, func(at uint64) {
			say.Part = int(100 * at / f.Size)
			c.sayCam(say)
		}); err != nil {
			if ctx.Err() != nil || cam.broken != nil || errors.Is(err, errCardBusy) {
				return got, err
			}
			if !errors.Is(err, errFull) && !errors.Is(err, syscall.ENOSPC) {
				c.bad[f.Key()] = time.Now()
			}
			log.Printf("camera: %s: %v", f.Name, err)
			wrong = err
			continue
		}
		got++
		poke(c.webWake)
	}
	return got, wrong
}

// mayStay: whether a photo that is taken while this is connected would be on the card. Asked again
// before every file, since the setting can be changed in between.
func (c *collector) mayStay(ctx context.Context, cam *camera) error {
	only, err := cam.OnlyToComputer(ctx)
	switch {
	case only:
		return errOnlyHere
	case err == nil:
		return nil
	case cam.broken != nil || isAnswer(err, answerBusy):
		return cardError(err)
	case c.settings().Trust:
		return nil
	}
	log.Printf("camera: %v", err)
	return errCantTell
}

// clearArriving: halves of files that nobody will go on with.
func (c *collector) clearArriving() {
	halves, _ := os.ReadDir(filepath.Join(c.photos, arriving))
	for _, h := range halves {
		if info, err := h.Info(); err == nil && time.Since(info.ModTime()) > leftOver {
			os.Remove(filepath.Join(c.photos, arriving, h.Name()))
		}
	}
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
	if f.Size-at+c.keepFree > freeOn(c.photos) {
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
	for ctx.Err() == nil {
		c.again(retryAfter)
		set := c.settings()
		next := time.Hour
		in, err := c.secret.site()
		switch {
		case err != nil:
			c.sayWeb(side{Doing: "keychain"})
			next = waits.busy
		case in.Token == "":
			c.sayWeb(side{Doing: "setup"})
		case set.Paused:
			c.sayWeb(side{Doing: "paused"})
		default:
			err := c.sendAll(ctx)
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

// sendAll sends what waits. One file that doesn't go is no reason not to send the others.
func (c *collector) sendAll(ctx context.Context) (wrong error) {
	done, failed, tried := 0, 0, map[string]bool{}
	for {
		todo := slices.DeleteFunc(c.all(here), func(k keyed) bool { return tried[k.Key] })
		if len(todo) == 0 || c.settings().Paused {
			return wrong
		}
		one := todo[0]
		if gone, err := c.gone(one); err != nil {
			return err
		} else if gone {
			continue
		}
		in, err := c.secret.site() // (each time: they may have signed in as someone else)
		if err != nil {
			return err
		}
		say := side{Doing: "sending", Name: one.Name, N: done + 1, Of: done + len(todo)}
		c.sayWeb(say)
		c.busy(true)
		unseen, err := newSite(in.Site, in.Token).send(ctx, one.Place, one.Name, one.Aside, func(at int64) {
			say.Part = int(100 * uint64(at) / max(one.Size, 1))
			c.sayWeb(say)
		})
		c.busy(false)
		r := one.record
		var nobody away
		switch status(err) {
		case http.StatusUnsupportedMediaType, http.StatusBadRequest, http.StatusRequestEntityTooLarge:
			r.State, r.Why = refused, err.Error()
			if err := c.put(one.Key, r); err != nil {
				return err
			}
			continue
		case http.StatusNotFound, http.StatusTooManyRequests:
			return err
		}
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, errSignIn) || errors.As(err, &nobody) {
				return err
			}
			log.Printf("site: %s: %v", one.Name, err)
			tried[one.Key] = true
			if wrong == nil {
				wrong = err
			}
			// (For want of room a smaller one may still go; else it is the site, not the file.)
			if failed++; failed >= 3 && status(err) != http.StatusInsufficientStorage {
				return err
			}
			continue
		}
		failed = 0
		why := ""
		if unseen {
			why = "kept there, but the site can't show it"
		}
		if err := c.isSent(one, why); err != nil {
			return err
		}
		done++
	}
}

// isSent: the site has read it back whole. Only now does the copy here go.
func (c *collector) isSent(one keyed, why string) error {
	place := one.Place
	one.State, one.Place, one.Why, one.Ref = sent, "", why, ""
	if err := c.put(one.Key, one.record); err != nil {
		return err
	}
	if place == "" {
		return nil
	}
	c.placing.Lock()
	defer c.placing.Unlock()
	if err := os.Remove(place); err != nil {
		log.Printf("%s stays here: %v", one.Name, err)
	}
	os.Remove(filepath.Dir(place)) // (only when it is empty)
	return nil
}

// gone: a file that is written down as here, but isn't (somebody moved it): the card is asked again.
func (c *collector) gone(one keyed) (bool, error) {
	c.placing.Lock()
	defer c.placing.Unlock()
	if _, err := os.Stat(one.Place); !errors.Is(err, fs.ErrNotExist) {
		return false, err
	}
	return true, c.lose(one.Key)
}
