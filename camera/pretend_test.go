package main

// A camera that isn't there: its SSH server and what listens behind it, as strict as the real one
// is said to be. Whatever could upset a real camera fails the test.

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"sort"
	"sync"
	"testing"
	"time"
	"unicode/utf16"

	"golang.org/x/crypto/ssh"
)

type pretendFile struct {
	path string
	data []byte
}
type pretendShot struct {
	taken time.Time
	files []pretendFile
	video bool
}

type pretend struct {
	t        *testing.T
	l        net.Listener
	print    string
	password string

	mu        sync.Mutex
	shots     []pretendShot
	saveTo    uint16
	card      bool
	busy      bool
	asksOn    bool // it keeps on asking for the password
	noSetting bool // its save setting can't be read
	silent    bool // it takes what it is asked, and says nothing
	changeAt  int  // after so many parts, photos only go to the computer
	dropAt    int  // breaks the connection after so many bytes, once
	served    int
	tries     int // passwords
	asked     map[uint16]int
	parts     []uint64 // where each part that was asked for began
	conns     []net.Conn
}

func pretendCamera(t *testing.T) *pretend {
	p := &pretend{t: t, password: "aB3!x=_9", saveTo: 0x11, card: true, asked: map[uint16]int{}}
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	signer, _ := ssh.NewSignerFromKey(key)
	p.print = fingerprint(signer.PublicKey())
	cfg := &ssh.ServerConfig{MaxAuthTries: 3, KeyboardInteractiveCallback: func(c ssh.ConnMetadata, ask ssh.KeyboardInteractiveChallenge) (*ssh.Permissions, error) {
		got, err := ask("", "", []string{"Password: "}, []bool{false})
		p.mu.Lock()
		p.tries++
		p.mu.Unlock()
		if p.asksOn {
			for range 10 {
				if _, err := ask("", "", []string{"Password: "}, []bool{false}); err != nil {
					return nil, err
				}
				p.tries++
			}
		}
		if err != nil || c.User() != "cam" || len(got) != 1 || got[0] != p.password {
			return nil, errors.New("no")
		}
		return nil, nil
	}}
	cfg.AddHostKey(signer)
	l, err := net.Listen("tcp", "127.0.0.2:0") // (not this computer's own address, as `look` sees it)
	if err != nil {
		l, err = net.Listen("tcp", "127.0.0.1:0") // (a Mac has only this one, see TestMain)
	}
	if err != nil {
		t.Fatal(err)
	}
	p.l = l
	t.Cleanup(p.off)
	go func() {
		for {
			raw, err := l.Accept()
			if err != nil {
				return
			}
			p.mu.Lock()
			p.conns = append(p.conns, raw)
			p.mu.Unlock()
			go func() {
				_, chans, reqs, err := ssh.NewServerConn(raw, cfg)
				if err != nil {
					raw.Close()
					return
				}
				go ssh.DiscardRequests(reqs)
				n := 0
				for ch := range chans {
					var to struct {
						Host  string
						Port  uint32
						From  string
						FromP uint32
					}
					if ch.ChannelType() != "direct-tcpip" || ssh.Unmarshal(ch.ExtraData(), &to) != nil || to.Host != "localhost" || to.Port != 15740 {
						ch.Reject(ssh.Prohibited, "administratively prohibited")
						continue
					}
					conn, reqs, _ := ch.Accept()
					go ssh.DiscardRequests(reqs)
					if n++; n == 1 {
						go p.commands(conn, raw)
					} else {
						go p.eventSide(conn)
					}
				}
			}()
		}
	}()
	return p
}

func (p *pretend) off() {
	p.l.Close()
	p.cut()
}

func (p *pretend) cut() {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, c := range p.conns {
		c.Close()
	}
	p.conns = nil
}

func (p *pretend) add(s ...pretendShot) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.shots = append(p.shots, s...)
	sort.Slice(p.shots, func(i, j int) bool { return p.shots[i].taken.Before(p.shots[j].taken) })
}

func (p *pretend) eventSide(c io.ReadWriteCloser) {
	kind, body, err := readPacket(c)
	if err != nil || kind != pktInitEvent || len(body) != 4 {
		p.t.Errorf("event channel began with %d", kind)
		c.Close()
		return
	}
	writePacket(c, pktInitEventAck, nil)
	writePacket(c, pktEvent, make([]byte, 18))
	writePacket(c, pktProbe, nil)
	if kind, _, err := readPacket(c); err == nil && kind != pktProbeAnswer {
		p.t.Errorf("a probe was answered with %d", kind)
	}
	io.Copy(io.Discard, c)
}

func le(vals ...any) []byte {
	var b bytes.Buffer
	for _, v := range vals {
		switch v := v.(type) {
		case []byte:
			b.Write(v)
		default:
			binary.Write(&b, binary.LittleEndian, v)
		}
	}
	return b.Bytes()
}

func ptpText(s string) []byte {
	if s == "" {
		return []byte{0}
	}
	u := utf16.Encode([]rune(s + "\x00"))
	return le(uint8(len(u)), u)
}

func (p *pretend) commands(c io.ReadWriteCloser, raw net.Conn) {
	defer c.Close()
	kind, body, err := readPacket(c)
	if err != nil || kind != pktInitCommand || len(body) < 16+4 {
		p.t.Errorf("began with %d", kind)
		return
	}
	writePacket(c, pktInitCommandAck, le(uint32(7), make([]byte, 16), utf16.Encode([]rune("ILCE-6700\x00")), uint32(0x10000)))
	open, step, last, extAsked := false, uint32(0), uint32(0), 0
	for {
		kind, body, err := readPacket(c)
		if err != nil {
			return
		}
		f := &fields{b: body}
		phase, op, number := f.u32(), f.u16(), f.u32()
		var q []uint32
		for len(f.b) >= 4 {
			q = append(q, f.u32())
		}
		if kind != pktRequest || phase != 1 {
			p.t.Errorf("packet %d with phase %d: nothing may be sent to the camera", kind, phase)
			return
		}
		if number != 0 && number != last+1 {
			p.t.Errorf("transaction %d after %d", number, last)
		}
		last = number
		p.mu.Lock()
		p.asked[op]++
		code, data := answerOK, []byte(nil)
		remote := open && step == 3
		var part int
		switch op {
		case opDeviceInfo:
			ops := []uint16{opDeviceInfo, opOpenSession, opConnect, opExtInfo, opDates, opContents, opData, opProperty}
			data = le(uint16(100), uint32(0x11), uint16(100), ptpText("Sony PTP Extensions"), uint16(0),
				uint32(len(ops)), ops, uint32(1), uint16(0xC203), uint32(0), uint32(0), uint32(1), uint16(0x3801),
				ptpText("Sony Corporation"), ptpText("ILCE-6700"), ptpText("3.0"), ptpText("0"))
		case opOpenSession:
			open = true
		case opConnect:
			if !open || q[0] != step+1 {
				p.t.Errorf("hello %d after %d", q[0], step)
			}
			step = q[0]
		case opExtInfo:
			if extAsked++; extAsked == 1 {
				data = le(uint16(0x12C), uint32(0), uint32(0))
			} else {
				data = le(uint16(0x12C), uint32(1), uint16(0xD222), uint32(0))
			}
		case opProperty:
			if p.noSetting {
				code = answerBadParameter
				break
			}
			data = le(uint16(propSaveTo), uint16(4), uint8(1), uint8(1), uint16(0x11), p.saveTo, uint8(0))
		case opDates:
			switch {
			case !remote || p.busy:
				code = answerNotSupported
			case !p.card:
				code = answerBadParameter
			default:
				data = le(uint32(len(p.shots)))
				for _, s := range p.shots {
					data = append(data, le(uint64(s.taken.UnixMilli()))...)
				}
			}
		case opContents:
			if len(q) != 5 || q[2] != 100 || q[3] != 1 || q[4] != 0 || len(p.shots) == 0 || !p.card || !remote {
				p.t.Errorf("a list asked for with %v: a real camera would hang", q)
			}
			data = p.contents(uint64(q[0]) | uint64(q[1])<<32)
		case opData:
			b, n := p.data(q)
			data, part = b, n
		default:
			p.t.Errorf("operation %#04x is not one that only reads", op)
			code = 0x2005
		}
		if p.changeAt > 0 && len(p.parts) >= p.changeAt {
			p.saveTo = saveToHost
		}
		if p.silent && op == opDates {
			p.mu.Unlock()
			continue
		}
		p.served += part
		drop := part > 0 && p.dropAt > 0 && p.served >= p.dropAt
		if drop {
			p.dropAt = 0
		}
		p.mu.Unlock()
		if data != nil {
			writePacket(c, pktStartData, le(number, uint64(len(data))))
			for len(data) > 65536 {
				writePacket(c, pktData, le(number, data[:65536]))
				data = data[65536:]
				if drop {
					raw.Close()
					return
				}
			}
			writePacket(c, pktEndData, le(number, data))
		}
		writePacket(c, pktResponse, le(code, number, uint32(1), uint32(2)))
	}
}

func (p *pretend) contents(after uint64) []byte {
	var list []byte
	n := 0
	for i, s := range p.shots {
		ms := uint64(s.taken.UnixMilli())
		if ms <= after || n == 100 {
			continue
		}
		n++
		list = append(list, le(uint32(1), uint32(0x20000+i), uint32(100), uint32(i+1), uint32(0), uint32(0), uint32(1),
			ms, ms, ms+7200000, ms+7200000, int32(0), uint32(0), uint32(0), uint32(3), []byte{1, 2, 3}, uint32(len(s.files)))...)
		for j, f := range s.files {
			list = append(list, le(uint16(j+1), uint16(0xBEEF), uint32(len(f.path)+1), []byte(f.path), uint8(0), uint32(0x3801), uint64(len(f.data)), make([]byte, 32))...)
			if s.video {
				list = append(list, le(uint32(0), uint32(1), make([]byte, 76), uint32(1), make([]byte, 16))...)
			} else {
				list = append(list, le(uint32(1), uint32(6192), uint32(4128), uint32(0), uint32(0))...)
			}
		}
	}
	return le(uint32(100), make([]byte, 0x90-4), uint32(n), list)
}

func (p *pretend) data(q []uint32) ([]byte, int) {
	if len(q) != 5 || q[1]>>24 != 1 {
		p.t.Errorf("a part asked for with %v", q)
		return []byte{}, 0
	}
	data := p.shots[q[0]-0x20000].files[(q[1]&0xFFFFFF)-1].data
	at, size, end := uint64(q[2])|uint64(q[3])<<32, uint64(q[4]&^(1<<31)), q[4]>>31 == 1
	if at+size > uint64(len(data)) || end != (at+size == uint64(len(data))) {
		p.t.Errorf("part %d+%d of %d, the end: %v", at, size, len(data), end)
		return []byte{}, 0
	}
	p.parts = append(p.parts, at)
	return data[at : at+size], int(size)
}
