package main

// The way in: with "Access Authentication" on (as a Sony camera comes), it only listens through
// SSH, with the user name, password and fingerprint that it shows on its own screen.

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"net"
	"strings"
	"time"

	"golang.org/x/crypto/ssh"
)

var (
	errRefused  = errors.New("the camera refused the user name or password")
	errOther    = errors.New("another device answered, not your camera")
	errSeenOnly = errors.New("only looking")
)

func fingerprint(key ssh.PublicKey) string {
	sum := sha256.Sum256(key.Marshal())
	return "SHA256:" + base64.RawStdEncoding.EncodeToString(sum[:])
}

// The camera has one key, of this kind; asked for first, so that what is compared is what it shows.
var keyKinds = []string{ssh.KeyAlgoECDSA256, ssh.KeyAlgoECDSA384, ssh.KeyAlgoECDSA521,
	ssh.KeyAlgoED25519, ssh.KeyAlgoRSASHA512, ssh.KeyAlgoRSASHA256}

func handshake(ctx context.Context, addr string, cfg *ssh.ClientConfig, wait time.Duration) (*ssh.Client, error) {
	d := net.Dialer{Timeout: wait}
	raw, err := d.DialContext(ctx, "tcp", addr)
	if err != nil {
		return nil, err
	}
	raw.SetDeadline(time.Now().Add(4 * wait))
	stop := context.AfterFunc(ctx, func() { raw.Close() })
	defer stop()
	conn, chans, reqs, err := ssh.NewClientConn(raw, addr, cfg)
	if err != nil {
		raw.Close()
		return nil, err
	}
	raw.SetDeadline(time.Time{})
	return ssh.NewClient(conn, chans, reqs), nil
}

// lookAt: the fingerprint of whatever answers at addr. Nothing is signed in to.
func lookAt(ctx context.Context, addr string, wait time.Duration) (string, error) {
	seen := ""
	_, err := handshake(ctx, addr, &ssh.ClientConfig{User: "nobody", HostKeyAlgorithms: keyKinds,
		HostKeyCallback: func(_ string, _ net.Addr, key ssh.PublicKey) error {
			seen = fingerprint(key)
			return errSeenOnly
		}}, wait)
	if seen != "" {
		return seen, nil
	}
	return "", err
}

type access struct{ User, Password, Fingerprint string }

// tunnel signs in to the camera. Its fingerprint is compared before the password is sent, so
// nothing else on the network ever gets that.
func tunnel(ctx context.Context, addr string, a access) (*ssh.Client, error) {
	if a.Fingerprint == "" {
		return nil, errOther
	}
	matched, asked := false, false
	c, err := handshake(ctx, addr, &ssh.ClientConfig{
		User: a.User, HostKeyAlgorithms: keyKinds,
		HostKeyCallback: func(_ string, _ net.Addr, key ssh.PublicKey) error {
			if matched = fingerprint(key) == a.Fingerprint; !matched {
				return errOther
			}
			return nil
		},
		// (The camera asks for the password as a question.)
		Auth: []ssh.AuthMethod{ssh.KeyboardInteractive(
			func(_, _ string, questions []string, _ []bool) ([]string, error) {
				// (Asked again, it was wrong: not said twice, the camera may lock out who guesses.)
				if asked && len(questions) > 0 {
					return nil, errRefused
				}
				asked = asked || len(questions) > 0
				answers := make([]string, len(questions))
				for i := range answers {
					answers[i] = a.Password
				}
				return answers, nil
			})},
	}, 5*time.Second)
	switch {
	case err == nil:
		return c, nil
	case errors.Is(err, errOther):
		return nil, errOther
	case errors.Is(err, errRefused), matched && strings.Contains(err.Error(), "unable to authenticate"):
		return nil, errRefused
	}
	return nil, err
}

// through dials the camera's own ports. ("localhost" by name: it refuses 127.0.0.1.)
func through(c *ssh.Client) dialer {
	return func(ctx context.Context, port string) (net.Conn, error) {
		ctx, stop := context.WithTimeout(ctx, 15*time.Second) // (it may never answer)
		defer stop()
		return c.DialContext(ctx, "tcp", net.JoinHostPort("localhost", port))
	}
}
