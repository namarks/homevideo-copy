package main

// Finding the camera on the Wi-Fi. It has no name there, and its address changes from one network
// to the next, so: first the addresses it had before, then whatever on this computer's own
// network answers on the port that the camera listens on. All that is ever sent to those is an SSH
// hello; the camera is known by its fingerprint.

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"sort"
	"sync"
	"syscall"
	"time"
)

const (
	sshPort  = "22"
	nearWait = 1500 * time.Millisecond
	atOnce   = 48
)

// networks: the private IPv4 networks this computer is on, each at most the 254 addresses around
// its own (a hotel's can have thousands).
func networks() []netip.Prefix {
	var out []netip.Prefix
	faces, _ := net.Interfaces()
	for _, face := range faces {
		if face.Flags&net.FlagUp == 0 || face.Flags&(net.FlagLoopback|net.FlagPointToPoint) != 0 {
			continue
		}
		addrs, _ := face.Addrs()
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok {
				if ip, ok := netip.AddrFromSlice(n.IP.To4()); ok && ip.IsPrivate() {
					bits, _ := n.Mask.Size()
					if p, err := ip.Prefix(max(bits, 24)); err == nil && p.Bits() < 31 {
						out = append(out, p)
					}
				}
			}
		}
	}
	return out
}

var skipOwn = true // (a pretend camera is on this computer itself)

type found struct{ Addr, Fingerprint string }

// look asks every address of nets. blocked: this computer itself wouldn't let us (on a Mac:
// Privacy & Security > Local Network).
func look(ctx context.Context, nets []netip.Prefix, port string) (out []found, blocked bool) {
	var all []netip.Addr
	seen := map[netip.Addr]bool{}
	own := map[string]bool{}
	if addrs, err := net.InterfaceAddrs(); err == nil {
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok {
				own[n.IP.String()] = true
			}
		}
	}
	for _, p := range nets {
		for a := p.Masked().Addr().Next(); p.Contains(a) && p.Contains(a.Next()); a = a.Next() {
			if !seen[a] && !(skipOwn && own[a.String()]) {
				seen[a] = true
				all = append(all, a)
			}
		}
	}
	var mu sync.Mutex
	var wg sync.WaitGroup
	refused, jobs := 0, make(chan netip.Addr)
	for range atOnce {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for a := range jobs {
				began := time.Now()
				addr := net.JoinHostPort(a.String(), port)
				print, err := lookAt(ctx, addr, nearWait)
				mu.Lock()
				if err == nil {
					out = append(out, found{addr, print})
				} else if errors.Is(err, syscall.EHOSTUNREACH) && time.Since(began) < 50*time.Millisecond {
					refused++
				}
				mu.Unlock()
			}
		}()
	}
	for _, a := range all {
		if ctx.Err() == nil {
			jobs <- a
		}
	}
	close(jobs)
	wg.Wait()
	sort.Slice(out, func(i, j int) bool { return out[i].Addr < out[j].Addr })
	return out, len(all) > 0 && refused > len(all)*9/10
}
