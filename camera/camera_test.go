package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// ---- a site that keeps to what src/homevideo/site/added.py says ------------------------

type pretendSite struct {
	*httptest.Server
	mu      sync.Mutex
	piece   int
	half    map[string]*halfFile
	kept    map[string][]byte // name -> file
	aside   map[string]bool
	fail    func(path string) int // a status to answer with instead
	lose    bool                  // takes the next piece, and its answer gets lost
	failFor string                // a file that never goes
	blind   bool                  // can't open a RAW
	oldRaw  bool                  // one that doesn't know RAW files yet
}
type halfFile struct {
	name, head string
	size       int64
	data       []byte
	sums       []string
	sizes      []int
	aside      bool
}

func startSite(t *testing.T) *pretendSite {
	s := &pretendSite{piece: 300_000, half: map[string]*halfFile{}, kept: map[string][]byte{}, aside: map[string]bool{}}
	s.Server = httptest.NewServer(s)
	t.Cleanup(s.Close)
	return s
}

func (s *pretendSite) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	body, _ := io.ReadAll(r.Body)
	say := func(status int, v map[string]any) { w.WriteHeader(status); json.NewEncoder(w).Encode(v) }
	if r.Header.Get("X-Requested-With") != "fetch" {
		say(403, map[string]any{"error": "missing X-Requested-With header"})
		return
	}
	if s.fail != nil {
		if n := s.fail(r.URL.Path); n != 0 {
			say(n, map[string]any{"error": "no"})
			return
		}
	}
	var ask map[string]any
	json.Unmarshal(body, &ask)
	if r.URL.Path == "/api/login" {
		if ask["username"] != "sam" || ask["password"] != "secret words" {
			say(401, map[string]any{"error": "wrong name or password"})
			return
		}
		http.SetCookie(w, &http.Cookie{Name: sessionCookie, Value: "token"})
		say(200, map[string]any{"user": map[string]any{}, "keeper": "Pat"})
		return
	}
	if c, err := r.Cookie(sessionCookie); err != nil || c.Value != "token" {
		say(401, map[string]any{"error": "sign in first"})
		return
	}
	rest := strings.Split(strings.Trim(strings.TrimPrefix(r.URL.Path, "/api/add"), "/"), "/")
	switch {
	case rest[0] == "":
		name, head, size := ask["name"].(string), ask["head"].(string), int64(ask["size"].(float64))
		if ask["level"] != "private" {
			say(400, map[string]any{"error": "Say who can see it."})
			return
		}
		if name == s.failFor {
			say(503, map[string]any{"error": "no"})
			return
		}
		if s.oldRaw && extOf(name) == ".arw" {
			say(415, map[string]any{"error": "This kind of file can't be kept here yet."})
			return
		}
		for _, b := range s.kept {
			sum := sha256.Sum256(b)
			if hex.EncodeToString(sum[:]) == ask["sha256"] {
				say(200, map[string]any{"key": "photo:1"})
				return
			}
		}
		not := fmt.Sprint(ask["not"])
		for id, h := range s.half {
			if h.name == name && h.head == head && h.size == size && !strings.Contains(not, id) {
				sums := [][]any{}
				for i := range h.sums {
					sums = append(sums, []any{h.sizes[i], h.sums[i]})
				}
				say(200, map[string]any{"id": id, "have": len(h.data), "piece": s.piece, "sums": sums})
				return
			}
		}
		id := fmt.Sprintf("%024x", len(s.half)+1+rand.Intn(1<<30))
		aside, _ := ask["aside"].(bool)
		s.half[id] = &halfFile{name: name, head: head, size: size, aside: aside}
		say(200, map[string]any{"id": id, "have": 0, "piece": s.piece, "sums": [][]any{}})
	case s.half[rest[0]] == nil:
		say(410, map[string]any{"error": "That file isn't being sent any more. Choose it again."})
	case len(rest) == 1:
		h := s.half[rest[0]]
		sum := sha256.Sum256(body)
		if hex.EncodeToString(sum[:]) != r.Header.Get("X-Piece-SHA256") {
			say(422, map[string]any{"error": "That piece arrived damaged."})
			return
		}
		if at, _ := strconv.Atoi(r.URL.Query().Get("at")); at != len(h.data) {
			say(409, map[string]any{"error": "Another piece is next.", "have": len(h.data)})
			return
		}
		h.data = append(h.data, body...)
		h.sums = append(h.sums, hex.EncodeToString(sum[:]))
		h.sizes = append(h.sizes, len(body))
		if s.lose {
			s.lose = false
			panic(http.ErrAbortHandler)
		}
		say(200, map[string]any{"have": len(h.data)})
	default:
		h := s.half[rest[0]]
		sum := sha256.Sum256([]byte(strings.Join(h.sums, "\n")))
		if hex.EncodeToString(sum[:]) != ask["pieces"] || int64(len(h.data)) != h.size {
			say(409, map[string]any{"error": "The file isn't all here yet.", "have": 0})
			return
		}
		if logins, ok := ask["logins"].([]any); ask["level"] != "private" || !ok || len(logins) != 0 {
			say(400, map[string]any{"error": "Say who can see it."})
			return
		}
		if only, _ := ask["aside"].(bool); only && rawExt[extOf(h.name)] {
			h.aside = true
		}
		if s.blind && rawExt[extOf(h.name)] && !h.aside {
			say(415, map[string]any{"error": "This picture can't be opened."})
			return
		}
		delete(s.half, rest[0])
		s.kept[h.name] = h.data
		s.aside[h.name] = h.aside
		if h.aside {
			say(200, map[string]any{"aside": true})
		} else {
			say(200, map[string]any{"key": "photo:2", "again": false})
		}
	}
}

// ---- pictures that aren't --------------------------------------------------------------

func made(name string, size int) pretendFile {
	b := make([]byte, size)
	rand.New(rand.NewSource(int64(size))).Read(b)
	copy(b, map[string]string{".jpg": "\xff\xd8\xff\xe1", ".arw": "II*\x00", ".hif": "\x00\x00\x00\x20ftypheix", ".mp4": "\x00\x00\x00\x20ftypXAVC"}[extOf(name)])
	return pretendFile{"A:/DCIM/100MSDCF/" + name, b}
}

var day = time.Date(2030, 5, 4, 10, 0, 0, 0, time.UTC)

func shot(minute int, files ...pretendFile) pretendShot {
	return pretendShot{taken: day.Add(time.Duration(minute) * time.Minute), files: files,
		video: extOf(files[0].path) == ".mp4"}
}

type setup struct {
	*collector
	cam  *pretend
	site *pretendSite
	dir  string
}

func start(t *testing.T) *setup {
	t.Helper()
	t.Setenv("HOME", t.TempDir())
	dir := t.TempDir()
	s, err := openStore(filepath.Join(dir, "settings"), filepath.Join(dir, "photos"))
	if err != nil {
		t.Fatal(err)
	}
	os.MkdirAll(s.photos, 0o755)
	cam, web := pretendCamera(t), startSite(t)
	c := newCollector(s, openSecrets(s.dir))
	c.secret.mac = false
	addr := cam.l.Addr().String()
	c.nets = func() []netip.Prefix { return []netip.Prefix{netip.MustParsePrefix("127.0.0.0/30")} }
	c.port = addr[strings.LastIndex(addr, ":")+1:]
	c.secret.set("camera", cam.password)
	c.secret.setSite(signedIn{web.URL, "token"})
	c.change(func(s *settings) {
		s.User, s.Fingerprint, s.Site, s.Known = "cam", cam.print, web.URL, []string{addr}
	})
	return &setup{c, cam, web, dir}
}

func (s *setup) visit(t *testing.T) int {
	t.Helper()
	n, err := s.round(context.Background(), s.settings())
	if err != nil {
		t.Fatalf("visit: %v", err)
	}
	return n
}

func (s *setup) send(t *testing.T) {
	t.Helper()
	if err := s.sendAll(context.Background()); err != nil {
		t.Fatalf("send: %v", err)
	}
}

func (s *setup) waiting() (names []string) {
	filepath.Walk(s.photos, func(p string, i os.FileInfo, err error) error {
		if err == nil && !i.IsDir() {
			names = append(names, i.Name())
		}
		return nil
	})
	return
}

// ---- tests -----------------------------------------------------------------------------

func TestFromTheCameraToTheSite(t *testing.T) {
	s := start(t)
	one, two, raw, clip := made("DSC00001.JPG", 1000), made("DSC00002.JPG", 9_000_123), made("DSC00002.ARW", partSize), made("C0001.MP4", 5000)
	s.cam.add(shot(1, one), shot(2, two, raw), shot(3, clip, made("C0001M01.XML", 50)))
	if n := s.visit(t); n != 3 {
		t.Fatalf("%d files came", n)
	}
	if s.left != 1 {
		t.Errorf("%d said to be left on the card", s.left)
	}
	info, err := os.Stat(s.all(here)[0].Place)
	if err != nil || !info.ModTime().Equal(day.Add(2*time.Minute)) {
		t.Errorf("a copy has its own time: %v %v", info.ModTime(), err)
	}
	s.send(t)
	for _, f := range []pretendFile{one, two, raw} {
		name := f.path[strings.LastIndex(f.path, "/")+1:]
		if !bytes.Equal(s.site.kept[name], f.data) {
			t.Errorf("%s is not the same on the site", name)
		}
	}
	if s.site.aside["DSC00002.JPG"] || !s.site.aside["DSC00002.ARW"] {
		t.Error("only the RAW beside a JPEG is kept aside")
	}
	if left := s.waiting(); len(left) != 0 {
		t.Errorf("still on this computer: %v", left)
	}
	asked := s.cam.asked[opData]
	if n := s.visit(t); n != 0 || s.cam.asked[opData] != asked {
		t.Error("what was sent is copied again")
	}
	// The card is emptied and the camera counts from 1 again: another photo of the same name.
	s.cam.shots = nil
	if n := s.visit(t); n != 0 { // (an empty card is never asked for its list: see pretend.commands)
		t.Error("something came from an empty card")
	}
	s.cam.add(shot(100, made("DSC00001.JPG", 1000)))
	if n := s.visit(t); n != 1 {
		t.Error("a new photo with an old name didn't come")
	}
	s.change(func(x *settings) { x.Video = true })
	s.cam.add(shot(101, clip))
	if n := s.visit(t); n != 1 {
		t.Error("the video didn't come once it was wanted")
	}
}

func TestALongList(t *testing.T) {
	s := start(t)
	for i := range 250 {
		s.cam.add(shot(i, made(fmt.Sprintf("DSC%05d.JPG", i+1), 100+i)))
	}
	if n := s.visit(t); n != 250 || s.cam.asked[opContents] != 3 {
		t.Errorf("%d files from %d pages", n, s.cam.asked[opContents])
	}
	s.cam.shots = s.cam.shots[:200] // (a page that ends exactly at the end is followed by an empty one)
	if n := s.visit(t); n != 0 {
		t.Error("they came twice")
	}
}

func TestTheCameraGoesAwayInBetween(t *testing.T) {
	s := start(t)
	big := made("DSC00001.ARW", 3*partSize+77)
	s.cam.add(shot(1, big))
	s.cam.dropAt = 2*partSize + 1 // (in the third part)
	if _, err := s.round(context.Background(), s.settings()); err == nil {
		t.Fatal("nobody noticed")
	}
	if len(s.all("")) != 0 {
		t.Fatal("half a file counts as here")
	}
	s.cam.parts = nil
	s.visit(t)
	if s.cam.parts[0] != 2*partSize {
		t.Errorf("it began again at %d", s.cam.parts[0])
	}
	got, _ := os.ReadFile(s.all(here)[0].Place)
	if !bytes.Equal(got, big.data) {
		t.Error("the file isn't the same")
	}
	if s.all(here)[0].Aside {
		t.Error("a RAW alone has nothing beside it")
	}
}

func TestAWrongPasswordIsTriedOnce(t *testing.T) {
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 100)))
	s.secret.set("camera", "wrong")
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	go s.cameraLoop(ctx)
	is := func(doing string) bool {
		for range 100 {
			s.mu.Lock()
			now := s.cam_().Doing
			s.mu.Unlock()
			if now == doing {
				return true
			}
			time.Sleep(20 * time.Millisecond)
		}
		return false
	}
	if !is("refused") {
		t.Fatal("it isn't said")
	}
	for range 3 {
		poke(s.camWake)
		time.Sleep(50 * time.Millisecond)
	}
	s.cam.mu.Lock()
	tries := s.cam.tries
	s.cam.mu.Unlock()
	if tries != 1 {
		t.Errorf("tried %d times", tries)
	}
	if again, err := openStore(s.store.dir, s.photos); err != nil || !again.settings().Refused {
		t.Error("forgotten at the next start")
	}
	p := newPage(s.collector, pageHost)
	if _, err := p.do(ctx, map[string]any{"do": "camera", "addr": s.cam.l.Addr().String(), "fingerprint": s.cam.print, "user": "cam", "password": s.cam.password}); err != nil {
		t.Error(err)
	}
	if !is("rest") {
		t.Error("the right password doesn't help")
	}
}

func (c *collector) cam_() side { return c.cam }

func TestNothingElseGetsThePassword(t *testing.T) {
	s := start(t)
	s.asked = true // (the whole network is looked through as well)
	s.change(func(x *settings) { x.Fingerprint = "SHA256:another" })
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errNotFound) {
		t.Errorf("got %v", err)
	}
	if s.cam.tries != 0 {
		t.Error("a password was sent to another device")
	}
}

// The pretend camera is at 127.0.0.2, or, where that doesn't exist, at this computer's own address.
func TestMain(m *testing.M) {
	if l, err := net.Listen("tcp", "127.0.0.2:0"); err == nil {
		l.Close()
	} else {
		skipOwn = false
	}
	os.Exit(m.Run())
}

func TestFoundOnTheNetwork(t *testing.T) {
	s := start(t)
	addr := s.settings().Known[0]
	all, _ := look(context.Background(), s.nets(), s.port)
	if len(all) != 1 || all[0] != (found{addr, s.cam.print}) {
		t.Errorf("found %v", all)
	}
	s.change(func(x *settings) { x.Known = nil })
	s.cam.add(shot(1, made("DSC00001.JPG", 100)))
	// Where it never was, the network is only looked through when somebody asks.
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errNewNet) {
		t.Errorf("a new network: %v", err)
	}
	// Also when it is on another one, too, that it does know.
	here, other := s.nets()[0], netip.MustParsePrefix("127.0.0.4/30")
	s.nets = func() []netip.Prefix { return []netip.Prefix{other, here} }
	s.change(func(x *settings) { x.Nets = []string{other.String()} })
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errNotFound) {
		t.Errorf("a new network beside a known one: %v", err)
	}
	s.asked = true
	if n := s.visit(t); n != 1 || s.settings().Known[0] != addr {
		t.Error("a camera with a new address isn't found")
	}
	// From then on by itself, but not each time.
	s.change(func(x *settings) { x.Known = nil })
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errNotFound) {
		t.Errorf("looked through again at once: %v", err)
	}
	s.swept = time.Time{}
	s.visit(t)
	s.cam.tries = 0
	if got, err := lookAt(context.Background(), addr, time.Second); err != nil || got != s.cam.print || s.cam.tries != 0 {
		t.Errorf("%v %v, %d passwords", got, err, s.cam.tries)
	}
}

func TestWhatTheCameraMaySay(t *testing.T) {
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 100)))
	try := func(want error) {
		t.Helper()
		if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, want) {
			t.Errorf("got %v, not %v", err, want)
		}
	}
	s.cam.saveTo = saveToHost
	try(errOnlyHere)
	if s.cam.asked[opContents] != 0 {
		t.Error("it stayed, though a photo taken now would be nowhere")
	}
	s.cam.saveTo = 0x10
	s.cam.card = false
	try(errNoCard)
	s.cam.card, s.cam.busy = true, true
	try(errCardBusy)
	s.cam.busy = false
	s.cam.noSetting = true
	try(errCantTell)
	s.change(func(x *settings) { x.Trust = true })
	s.cam.shots[0].files[0].data = []byte("this is no picture at all")
	s.cam.add(shot(0, made("DSC00000.JPG", 100))) // (older, so after it)
	if n, err := s.round(context.Background(), s.settings()); err == nil || n != 1 || s.all("")[0].Name != "DSC00000.JPG" {
		t.Errorf("something that is no picture was taken for one, or kept another from coming: %d, %v", n, err)
	}
	if n := s.visit(t); n != 0 {
		t.Error("it was tried again right away")
	}
}

func TestABurstAcrossTwoPages(t *testing.T) {
	s := start(t)
	for i := range 200 {
		s.cam.add(pretendShot{taken: day.Add(time.Duration(i/7) * time.Second), files: []pretendFile{made(fmt.Sprintf("DSC%05d.JPG", i+1), 100+i)}})
	}
	if n := s.visit(t); n != 200 || s.missed != 0 {
		t.Errorf("%d came, %d missed", n, s.missed)
	}
}

func TestTheSettingChangesInBetween(t *testing.T) {
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 100)), shot(2, made("DSC00002.JPG", 100)))
	s.cam.changeAt = 1
	if n, err := s.round(context.Background(), s.settings()); n != 1 || !errors.Is(err, errOnlyHere) {
		t.Errorf("%d, %v", n, err)
	}
}

func TestTheCameraFallsSilent(t *testing.T) {
	old := waits.silence
	waits.silence = 300 * time.Millisecond
	defer func() { waits.silence = old }()
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 100)))
	s.cam.silent = true
	ended := make(chan error, 1)
	go func() { _, err := s.round(context.Background(), s.settings()); ended <- err }()
	select {
	case err := <-ended:
		if err == nil {
			t.Error("nobody noticed")
		}
	case <-time.After(10 * time.Second):
		t.Fatal("it waits for ever")
	}
}

func TestOneFileKeepsNoOtherFromGoing(t *testing.T) {
	s := start(t)
	for i := range 4 {
		s.cam.add(shot(i, made(fmt.Sprintf("DSC%05d.JPG", i+1), 1000+i)))
	}
	s.visit(t)
	s.site.failFor = "DSC00004.JPG" // (the first to go)
	if err := s.sendAll(context.Background()); status(err) != 503 || len(s.site.kept) != 3 || len(s.waiting()) != 1 {
		t.Errorf("%v, %d there, waiting: %v", err, len(s.site.kept), s.waiting())
	}
}

func TestARawThatTheSiteCantShow(t *testing.T) {
	lookAgain = time.Millisecond
	s := start(t)
	s.site.blind = true
	s.cam.add(shot(1, made("DSC00001.ARW", 1000)))
	s.visit(t)
	s.send(t)
	if r := s.all(sent); len(r) != 1 || r[0].Why == "" || !s.site.aside["DSC00001.ARW"] {
		t.Errorf("%v", r)
	}
}

func TestAskedAgainItIsNotSaidTwice(t *testing.T) {
	s := start(t)
	s.cam.asksOn = true
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errRefused) {
		t.Errorf("got %v", err)
	}
	if s.cam.tries != 1 {
		t.Errorf("said %d times", s.cam.tries)
	}
}

func TestNoPasswordNoVisit(t *testing.T) {
	s := start(t)
	s.secret.set("camera", "")
	if _, err := s.round(context.Background(), s.settings()); !errors.Is(err, errKeychain) || s.cam.tries != 0 {
		t.Errorf("%v, %d tries", err, s.cam.tries)
	}
}

func TestTheSiteGoesAwayInBetween(t *testing.T) {
	s := start(t)
	big := made("DSC00001.JPG", 2_000_000)
	s.cam.add(shot(1, big))
	s.visit(t)
	n := 0
	s.site.fail = func(path string) int {
		if n++; n > 3 {
			return 503
		}
		return 0
	}
	if err := s.sendAll(context.Background()); status(err) != 503 {
		t.Fatalf("got %v", err)
	}
	if len(s.waiting()) != 1 {
		t.Fatal("the copy here is gone before the site has it")
	}
	s.site.fail = nil
	s.site.lose = true
	if err := s.sendAll(context.Background()); err == nil {
		t.Fatal("nobody noticed")
	}
	s.send(t)
	if !bytes.Equal(s.site.kept["DSC00001.JPG"], big.data) || len(s.waiting()) != 0 {
		t.Error("it didn't arrive whole")
	}
}

func TestAnotherHalfFileIsLeftAlone(t *testing.T) {
	s := start(t)
	one := made("DSC00001.JPG", 2_000_000)
	s.cam.add(shot(1, one))
	s.visit(t)
	head := sha256.Sum256(one.data[:1<<20])
	other := &halfFile{name: "DSC00001.JPG", head: hex.EncodeToString(head[:]), size: 2_000_000,
		data: make([]byte, 5), sums: []string{strings.Repeat("0", 64)}, sizes: []int{5}}
	s.site.half["abc"] = other
	s.send(t)
	if !bytes.Equal(s.site.kept["DSC00001.JPG"], one.data) || s.site.half["abc"] != other {
		t.Error("it went on with somebody else's half")
	}
}

func TestWhatTheSiteCantKeepStaysHere(t *testing.T) {
	s := start(t)
	s.site.oldRaw = true
	s.cam.add(shot(1, made("DSC00001.ARW", 5000), made("DSC00001.JPG", 4000)))
	s.visit(t)
	s.send(t)
	if no := s.all(refused); len(no) != 1 || no[0].Why == "" || len(s.waiting()) != 1 || s.waiting()[0] != "DSC00001.ARW" {
		t.Fatalf("%v, waiting: %v", no, s.waiting())
	}
	if n := s.visit(t); n != 0 {
		t.Error("it was copied again")
	}
	s.site.oldRaw = false
	s.again(0)
	s.send(t)
	if len(s.waiting()) != 0 || !s.site.aside["DSC00001.ARW"] {
		t.Error("it didn't go once the site could keep it")
	}
	s.secret.setSite(signedIn{s.site.URL, "old"})
	if err := s.sendAll(context.Background()); err != nil {
		t.Error("nothing to send, so nothing to sign in for")
	}
	s.cam.add(shot(2, made("DSC00002.JPG", 4000)))
	s.visit(t)
	if err := s.sendAll(context.Background()); !errors.Is(err, errSignIn) || len(s.waiting()) != 1 {
		t.Errorf("got %v", err)
	}
}

func TestStoppedAtAnyMoment(t *testing.T) {
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 4000)))
	s.visit(t)
	os.Remove(s.all(here)[0].Place) // (written down, but stopped before the file had its name)
	if other, err := s.newPlace("DSC00001.JPG", day.Add(time.Minute)); err != nil || other == s.all(here)[0].Place {
		t.Error("another photo gets its place")
	}
	if again, _ := openStore(s.store.dir, s.photos); len(again.all("")) != 0 {
		t.Error("the next start takes it for here")
	}
	s.send(t)
	if n := s.visit(t); n != 1 {
		t.Error("it is never copied")
	}
	again, err := openStore(s.store.dir, s.photos)
	if err != nil || len(again.all(here)) != 1 || again.settings().Fingerprint != s.cam.print {
		t.Errorf("not remembered: %v", err)
	}
	// (An iPhone gives the app's folder another name with every new version.)
	moved := filepath.Join(t.TempDir(), "moved")
	if err := os.Rename(s.photos, moved); err != nil {
		t.Fatal(err)
	}
	if again, err := openStore(s.store.dir, moved); err != nil || len(again.all(here)) != 1 || !strings.HasPrefix(again.all(here)[0].Place, moved) {
		t.Errorf("lost when its folder moves: %v", err)
	}
	// (So did an earlier version with a folder that was given from where it was started.)
	t.Chdir(filepath.Dir(moved))
	b, _ := json.Marshal(map[string]record{"k": {Name: "a", Place: strings.TrimPrefix(again.all(here)[0].Place, s.photos+"/"), State: here}})
	b = bytes.Replace(b, []byte(`"place":"`), []byte(`"place":"moved/`), 1)
	os.WriteFile(filepath.Join(s.store.dir, "files.json"), b, 0o600)
	if old, err := openStore(s.store.dir, "moved"); err != nil || len(old.all(here)) != 1 {
		t.Errorf("an older list loses its files: %v", err)
	}
	os.WriteFile(filepath.Join(s.store.dir, "files.json"), []byte("{"), 0o600)
	if _, err := openStore(s.store.dir, s.photos); err == nil {
		t.Error("a broken list is taken for an empty one")
	}
}

func TestNoFileLeavesItsFolder(t *testing.T) {
	s := start(t)
	for _, name := range []string{"../../x.JPG", "..", "a\\b:c.JPG", "\x00.JPG", "DSC00001.JPG"} {
		place, err := s.newPlace(name, day)
		if err != nil || filepath.Dir(place) != filepath.Join(s.photos, day.Local().Format("2006-01-02")) {
			t.Errorf("%q goes to %q (%v)", name, place, err)
		}
	}
}

func TestThePageIsOnlyForItself(t *testing.T) {
	s := start(t)
	s.cam.add(shot(1, made("DSC00001.JPG", 4000)))
	p := newPage(s.collector, pageHost)
	ask := func(method, path, host, key, body string) (int, string) {
		r := httptest.NewRequest(method, "http://"+host+path, strings.NewReader(body))
		r.Header.Set("X-Key", key)
		w := httptest.NewRecorder()
		p.ServeHTTP(w, r)
		return w.Code, w.Body.String()
	}
	for _, x := range []struct {
		method, path, host, key string
		want                    int
	}{{"GET", "/", pageHost, "", 200}, {"GET", "/", "evil.example", "", 403}, {"GET", "/state", pageHost, "", 403},
		{"GET", "/state", "evil.example:48731", p.key, 403}, {"POST", "/do", pageHost, "guess", 403}, {"GET", "/state", pageHost, p.key, 200}} {
		if got, _ := ask(x.method, x.path, x.host, x.key, "{}"); got != x.want {
			t.Errorf("%v: %d", x, got)
		}
	}
	if _, said := ask("GET", "/state", pageHost, p.key, ""); strings.Contains(said, s.cam.password) || strings.Contains(said, "token") {
		t.Error("the page is told a secret")
	}
	do := func(body map[string]any) string {
		b, _ := json.Marshal(body)
		_, said := ask("POST", "/do", pageHost, p.key, string(b))
		return said
	}
	if said := do(map[string]any{"do": "site", "site": s.site.URL, "login": "sam", "password": "no"}); !strings.Contains(said, "wrong name or password") {
		t.Error(said)
	}
	if said := do(map[string]any{"do": "site", "site": s.site.URL, "login": "sam", "password": "secret words"}); !strings.Contains(said, "ok") {
		t.Error(said)
	}
	if _, said := ask("GET", "/state", pageHost, p.key, ""); !strings.Contains(said, `"keeper":"Pat"`) {
		t.Error("it isn't said who else sees them")
	}
	addr := s.cam.l.Addr().String()
	if said := do(map[string]any{"do": "camera", "addr": addr, "fingerprint": s.cam.print, "user": "cam", "password": "nope"}); !strings.Contains(said, "didn't take") {
		t.Error(said)
	}
	if said := do(map[string]any{"do": "camera", "addr": addr, "fingerprint": s.cam.print, "user": "cam", "password": s.cam.password}); !strings.Contains(said, "ok") {
		t.Error(said)
	}
}

func TestSiteAddress(t *testing.T) {
	for typed, want := range map[string]string{" media.example.com/x ": "https://media.example.com", "https://a.b/": "https://a.b",
		"http://a.b": "", "http://127.0.0.1:80": "http://127.0.0.1:80", "https://me:pw@a.b": "", "": "", "ftp://a.b": ""} {
		if got, err := siteAddress(typed); got != want || (err == nil) != (want != "") {
			t.Errorf("%q: %q %v", typed, got, err)
		}
	}
}

// TestRealSite sends to a site that is running (tests/test_from_camera.py starts one).
func TestRealSite(t *testing.T) {
	lookAgain = time.Millisecond
	base := os.Getenv("FROM_CAMERA_SITE")
	if base == "" {
		t.Skip("no site")
	}
	to := newSite(base, "")
	token, keeper, err := to.signIn(context.Background(), os.Getenv("FROM_CAMERA_LOGIN"), os.Getenv("FROM_CAMERA_PASSWORD"))
	if err != nil {
		t.Fatal(err)
	}
	if keeper == nil || *keeper != os.Getenv("FROM_CAMERA_KEEPER") {
		t.Errorf("who else sees them: %v", keeper)
	}
	to.token = token
	for _, place := range filepath.SplitList(os.Getenv("FROM_CAMERA_FILES")) {
		aside := strings.HasSuffix(place, "beside.ARW")
		for range 2 { // (the second time it is there)
			if _, err := to.send(context.Background(), place, filepath.Base(place), aside, func(int64) {}); err != nil {
				t.Errorf("%s: %v", place, err)
			}
		}
	}
}

// TestShow keeps a pretend camera and site up for looking at the page by hand:
// FROM_CAMERA_SHOW=1 go test -run TestShow -timeout 0 .
func TestShow(t *testing.T) {
	if os.Getenv("FROM_CAMERA_SHOW") == "" {
		t.Skip("only by hand")
	}
	s := start(t)
	fresh, err := openStore(filepath.Join(t.TempDir(), "new"), s.photos)
	if err != nil {
		t.Fatal(err)
	}
	c := newCollector(fresh, s.secret)
	c.port, c.nets = s.port, s.nets
	for i := range 6 {
		s.cam.add(shot(i, made(fmt.Sprintf("DSC%05d.JPG", i+1), 2_000_000+i)))
	}
	s.cam.add(shot(7, made("DSC00007.JPG", 900_000), made("DSC00007.ARW", 2_500_000)), shot(9, made("C0001.MP4", 9000)))
	s.secret.setSite(signedIn{})
	os.WriteFile(os.Getenv("FROM_CAMERA_SHOW"), []byte(s.site.URL+"\n"+s.cam.l.Addr().String()+"\n"+s.cam.print), 0o600)
	go c.cameraLoop(context.Background())
	go c.siteLoop(context.Background())
	l, host, err := listen()
	if err != nil {
		t.Fatal(err)
	}
	http.Serve(l, newPage(c, host))
}
