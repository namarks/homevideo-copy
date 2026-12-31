package main

// Sending to the family site, the way its own Add page does (POST /api/add; see
// src/homevideo/site/added.py): in pieces with their sums, carried on where it was cut off, and
// "finish" answers only once the site has read the whole file back from its disk. Everything goes
// there private.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

const sessionCookie = "homevideo_session"

var errSignIn = errors.New("sign in to your site again")

// refusal is an answer of the site that isn't yes.
type refusal struct {
	status int
	say    string
	have   int64
}

func (e *refusal) Error() string { return e.say }

type site struct {
	base, token string
	client      *http.Client
}

func newSite(base, token string) *site {
	return &site{strings.TrimRight(base, "/"), token, &http.Client{
		Timeout: 10 * time.Minute,
		// (The site doesn't send anyone elsewhere; a hotel's sign-in page does, and gets nothing.)
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

// siteAddress makes "media.example.com" an address. Only https, except on this computer itself.
func siteAddress(typed string) (string, error) {
	typed = strings.TrimSpace(typed)
	if typed != "" && !strings.Contains(typed, "://") {
		typed = "https://" + typed
	}
	u, err := url.Parse(typed)
	if err != nil || u.Host == "" || u.User != nil {
		return "", errors.New("type the address of your site")
	}
	ip := net.ParseIP(u.Hostname())
	if u.Scheme != "https" && !(u.Scheme == "http" && (u.Hostname() == "localhost" || ip != nil && ip.IsLoopback())) {
		return "", errors.New("the address has to begin with https://")
	}
	return u.Scheme + "://" + u.Host, nil
}

func (s *site) call(ctx context.Context, method, path, kind string, body []byte, sum string) (map[string]any, *http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, method, s.base+path, bytes.NewReader(body))
	if err != nil {
		return nil, nil, err
	}
	req.Header.Set("X-Requested-With", "fetch")
	req.Header.Set("User-Agent", "from-camera")
	if kind != "" {
		req.Header.Set("Content-Type", kind)
	}
	if sum != "" {
		req.Header.Set("X-Piece-SHA256", sum)
	}
	if s.token != "" {
		req.AddCookie(&http.Cookie{Name: sessionCookie, Value: s.token})
	}
	res, err := s.client.Do(req)
	if err != nil {
		return nil, nil, err
	}
	defer res.Body.Close()
	b, err := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	if err != nil {
		return nil, nil, err
	}
	var said map[string]any
	if json.Unmarshal(b, &said) != nil || said == nil {
		return nil, nil, fmt.Errorf("something else than your site answered (%d)", res.StatusCode)
	}
	if res.StatusCode != http.StatusOK {
		say, _ := said["error"].(string)
		have, ok := said["have"].(float64)
		if !ok {
			have = -1
		}
		if res.StatusCode == http.StatusUnauthorized && path != "/api/login" {
			return nil, nil, errSignIn
		}
		return nil, nil, &refusal{res.StatusCode, say, int64(have)}
	}
	return said, res, nil
}

func (s *site) json(ctx context.Context, path string, body any) (map[string]any, *http.Response, error) {
	b, err := json.Marshal(body)
	if err != nil {
		return nil, nil, err
	}
	return s.call(ctx, "POST", path, "application/json", b, "")
}

// signIn: what this computer is signed in with from then on. The password isn't kept.
func (s *site) signIn(ctx context.Context, name, password string) (string, error) {
	_, res, err := s.json(ctx, "/api/login", map[string]string{"username": name, "password": password})
	if err != nil {
		return "", err
	}
	for _, c := range res.Cookies() {
		if c.Name == sessionCookie && c.Value != "" {
			return c.Value, nil
		}
	}
	return "", errors.New("your site answered, but didn't sign this computer in")
}

func status(err error) int {
	var r *refusal
	if errors.As(err, &r) {
		return r.status
	}
	return 0
}

// send brings one file there. Without an error the site has it, whole.
func (s *site) send(ctx context.Context, place, name string, aside bool, progress func(int64)) error {
	f, err := os.Open(place)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	size := info.Size()
	head, whole := sha256.New(), sha256.New()
	if _, err := io.CopyN(head, f, min(size, 1<<20)); err != nil {
		return err
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return err
	}
	if _, err := io.Copy(whole, f); err != nil {
		return err
	}
	ask := map[string]any{"name": name, "size": size, "modified": float64(info.ModTime().UnixMilli()) / 1000,
		"head": hex.EncodeToString(head.Sum(nil)), "sha256": hex.EncodeToString(whole.Sum(nil)),
		"level": "private", "logins": []string{}}
	if aside {
		ask["aside"] = true
	}
	var not []string
	for try := 0; try < 4; try++ {
		if not != nil {
			ask["not"] = not
		}
		said, _, err := s.json(ctx, "/api/add", ask)
		if err != nil {
			return err
		}
		if key, _ := said["key"].(string); key != "" {
			return nil // (it was there already)
		}
		id, _ := said["id"].(string)
		have, _ := said["have"].(float64)
		piece, _ := said["piece"].(float64)
		if id == "" || piece < 1 || piece > 64<<20 {
			return errors.New("your site answered something that this program doesn't know")
		}
		at := int64(have)
		sums, same := s.compare(f, said["sums"], at)
		if !same { // (another file began like this one: that half is left alone)
			not = append(not, id)
			continue
		}
		again, err := s.pieces(ctx, f, id, at, size, int64(piece), sums, progress)
		if err != nil {
			return err
		}
		if !again {
			return nil
		}
	}
	return errors.New("your site couldn't put the file together")
}

// compare: whether the pieces that are there are this file's, and their sums.
func (s *site) compare(f *os.File, said any, have int64) ([]string, bool) {
	list, _ := said.([]any)
	var sums []string
	at := int64(0)
	for _, one := range list {
		pair, _ := one.([]any)
		if len(pair) != 2 {
			return nil, false
		}
		n, _ := pair[0].(float64)
		sum, _ := pair[1].(string)
		if n < 1 || n > 64<<20 {
			return nil, false
		}
		b := make([]byte, int(n))
		if _, err := f.ReadAt(b, at); err != nil {
			return nil, false
		}
		if got := sha256.Sum256(b); hex.EncodeToString(got[:]) != sum {
			return nil, false
		}
		sums = append(sums, sum)
		at += int64(n)
	}
	return sums, at == have
}

func (s *site) pieces(ctx context.Context, f *os.File, id string, at, size, piece int64, sums []string, progress func(int64)) (again bool, err error) {
	buf := make([]byte, piece)
	for at < size {
		b := buf[:min(piece, size-at)]
		if _, err := f.ReadAt(b, at); err != nil {
			return false, err
		}
		got := sha256.Sum256(b)
		sum := hex.EncodeToString(got[:])
		_, _, err := s.call(ctx, "POST", fmt.Sprintf("/api/add/%s?at=%d", id, at), "application/octet-stream", b, sum)
		var r *refusal
		if errors.As(err, &r) {
			switch {
			case r.status == http.StatusConflict && r.have == at+int64(len(b)): // (it came; the answer got lost)
			case r.status == http.StatusConflict, r.status == http.StatusGone, r.status == http.StatusUnprocessableEntity:
				return true, nil
			default:
				return false, err
			}
		} else if err != nil {
			return false, err
		}
		sums = append(sums, sum)
		at += int64(len(b))
		progress(at)
	}
	all := sha256.Sum256([]byte(strings.Join(sums, "\n")))
	said, _, err := s.json(ctx, "/api/add/"+id+"/finish", map[string]any{"pieces": hex.EncodeToString(all[:])})
	if st := status(err); st == http.StatusConflict || st == http.StatusGone {
		return true, nil
	} else if err != nil {
		return false, err
	}
	key, _ := said["key"].(string)
	kept, _ := said["aside"].(bool)
	if key == "" && !kept {
		return false, errors.New("your site answered something that this program doesn't know")
	}
	return false, nil
}
