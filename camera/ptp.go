package main

// What a Sony camera with "PC Remote" on says and understands: PTP over the network (PTP/IP),
// and the few Sony operations that read its memory card while the camera stays usable.
//
// Only what reads is here. There is no operation in this file that takes a picture, changes a
// setting, or writes to or deletes from the card, and none may be added.
//
// What the operations mean and how their answers are laid out was learned from the notes of the
// alpha2go project (github.com/knallli/alpha2go, Apache-2.0, "docs/protocol.md"), whose author
// tried them on an ILCE-6700. Its notes carry a warning that is kept to here: a contents list
// asked for with other parameters than these, or of an empty card, can hang the camera until it
// is switched off and on.

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"sync"
	"time"
	"unicode/utf16"
)

const (
	pktInitCommand    = 1
	pktInitCommandAck = 2
	pktInitEvent      = 3
	pktInitEventAck   = 4
	pktInitFail       = 5
	pktRequest        = 6
	pktResponse       = 7
	pktEvent          = 8
	pktStartData      = 9
	pktData           = 10
	pktCancel         = 11
	pktEndData        = 12
	pktProbe          = 13
	pktProbeAnswer    = 14
)

const (
	opDeviceInfo  uint16 = 0x1001
	opOpenSession uint16 = 0x1002
	opConnect     uint16 = 0x9201 // Sony: the three steps of saying hello
	opExtInfo     uint16 = 0x9202
	opDates       uint16 = 0x923B // when everything on the card was taken
	opContents    uint16 = 0x923C // a page of what is on the card
	opData        uint16 = 0x923D // a part of one file
	opProperty    uint16 = 0x9251 // one setting, read

	answerOK           uint16 = 0x2001
	answerNotSupported uint16 = 0x2005
	answerNoStore      uint16 = 0x2013
	answerBusy         uint16 = 0x2019
	answerBadParameter uint16 = 0x201D

	propSaveTo uint16 = 0xD222 // where a new photo goes while a computer is connected
	saveToHost        = 0x01   // ... only to the computer: not on the card

	ptpPort   = "15740"
	pageSize  = 100     // contents in one page of the list, as the camera is asked
	partSize  = 4 << 20 // of a file, in one go
	maxPacket = 64 << 20
	listStart = 0x90 // where the list begins in its answer
)

var (
	errNoCard   = errors.New("there is no memory card in the camera")
	errCardBusy = errors.New("the camera is busy with its card right now")
)

type ptpError struct{ op, code uint16 }

func (e *ptpError) Error() string {
	return fmt.Sprintf("the camera answered %#04x to %#04x", e.code, e.op)
}

func isAnswer(err error, codes ...uint16) bool {
	var p *ptpError
	if errors.As(err, &p) {
		for _, c := range codes {
			if p.code == c {
				return true
			}
		}
	}
	return false
}

func writePacket(w io.Writer, kind uint32, body []byte) error {
	b := make([]byte, 8, 8+len(body))
	binary.LittleEndian.PutUint32(b, uint32(8+len(body)))
	binary.LittleEndian.PutUint32(b[4:], kind)
	_, err := w.Write(append(b, body...))
	return err
}

func readPacket(r io.Reader) (uint32, []byte, error) {
	var head [8]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		return 0, nil, err
	}
	n := binary.LittleEndian.Uint32(head[:])
	if n < 8 || n > maxPacket {
		return 0, nil, fmt.Errorf("the camera sent something that can't be read (%d bytes)", n)
	}
	body := make([]byte, n-8)
	_, err := io.ReadFull(r, body)
	return binary.LittleEndian.Uint32(head[4:]), body, err
}

// fields reads little-endian values one after another; err is set once there are too few bytes.
type fields struct {
	b   []byte
	err error
}

func (f *fields) take(n uint64) []byte {
	if f.err != nil || n > uint64(len(f.b)) {
		f.err = io.ErrUnexpectedEOF
		return nil
	}
	b := f.b[:n]
	f.b = f.b[n:]
	return b
}
func (f *fields) u8() uint8 {
	if b := f.take(1); b != nil {
		return b[0]
	}
	return 0
}
func (f *fields) u16() uint16 {
	if b := f.take(2); b != nil {
		return binary.LittleEndian.Uint16(b)
	}
	return 0
}
func (f *fields) u32() uint32 {
	if b := f.take(4); b != nil {
		return binary.LittleEndian.Uint32(b)
	}
	return 0
}
func (f *fields) u64() uint64 {
	if b := f.take(8); b != nil {
		return binary.LittleEndian.Uint64(b)
	}
	return 0
}
func (f *fields) text() string { // a PTP string: how many letters, then UTF-16
	b := f.take(2 * uint64(f.u8()))
	u := make([]uint16, len(b)/2)
	for i := range u {
		u[i] = binary.LittleEndian.Uint16(b[2*i:])
	}
	return strings.TrimRight(string(utf16.Decode(u)), "\x00")
}

// dialer opens a connection to a port of the camera itself.
type dialer func(ctx context.Context, port string) (net.Conn, error)

// camera is a connection to one, ready to be asked what is on its card.
type camera struct {
	cmd, evt net.Conn
	last     uint32
	broken   error
	once     sync.Once
	silence  time.Duration // how long it may say nothing
	hangUp   func()        // ends the whole connection: closing a channel alone doesn't end a read on it

	Model string
}

// quiet breaks the connection when a read takes too long: the tunnel has no deadlines of its own.
func (c *camera) quiet(f func() error) error {
	t := time.AfterFunc(c.silence, c.Close)
	defer t.Stop()
	return f()
}

func (c *camera) Close() {
	c.once.Do(func() {
		c.cmd.Close()
		if c.evt != nil {
			c.evt.Close()
		}
		c.hangUp()
	})
}

// openCamera says hello. id is this computer's own number, the same every time.
func openCamera(ctx context.Context, dial dialer, hangUp func(), id [16]byte, silence time.Duration) (cam *camera, err error) {
	if id == ([16]byte{}) {
		rand.Read(id[:])
	}
	cmd, err := dial(ctx, ptpPort)
	if err != nil {
		return nil, err
	}
	c := &camera{cmd: cmd, silence: silence, hangUp: hangUp}
	defer func() {
		if err != nil {
			c.Close()
		}
	}()
	stop := context.AfterFunc(ctx, c.Close)
	defer stop()

	hello := append([]byte(nil), id[:]...)
	for _, u := range utf16.Encode([]rune("From Camera\x00")) {
		hello = binary.LittleEndian.AppendUint16(hello, u)
	}
	hello = binary.LittleEndian.AppendUint32(hello, 0x00010000)
	kind, body, err := c.exchange(cmd, pktInitCommand, hello)
	if err != nil {
		return nil, err
	}
	if kind != pktInitCommandAck || len(body) < 20 {
		return nil, errors.New("the camera didn't accept this computer")
	}
	evt, err := dial(ctx, ptpPort)
	if err != nil {
		return nil, err
	}
	c.evt = evt
	if kind, _, err = c.exchange(evt, pktInitEvent, body[:4]); err != nil {
		return nil, err
	}
	if kind != pktInitEventAck {
		return nil, errors.New("the camera didn't accept this computer")
	}
	go c.events()

	info, err := c.ask(ctx, opDeviceInfo)
	if err != nil {
		return nil, err
	}
	able, model, err := readDeviceInfo(info)
	if err != nil {
		return nil, err
	}
	c.Model = model
	for _, op := range []uint16{opDates, opContents, opData} {
		if !able[op] {
			return nil, fmt.Errorf("this camera (%s) can't hand over what is on its card this way", model)
		}
	}
	if _, err = c.ask(ctx, opOpenSession, 1); err != nil {
		return nil, err
	}
	for _, step := range []uint32{1, 2} {
		if _, err = c.ask(ctx, opConnect, step, 0, 0); err != nil {
			return nil, err
		}
	}
	for try := 0; ; try++ { // (it needs a moment before it knows what it can do)
		b, err := c.ask(ctx, opExtInfo, 0x12C, 1)
		if err != nil {
			return nil, err
		}
		if len(b) > 10 {
			break
		}
		if try == 30 {
			return nil, errors.New("the camera didn't get ready")
		}
		select {
		case <-time.After(100 * time.Millisecond):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	if _, err = c.ask(ctx, opConnect, 3, 0, 0); err != nil {
		return nil, err
	}
	return c, nil
}

func (c *camera) exchange(conn net.Conn, kind uint32, body []byte) (got uint32, answer []byte, err error) {
	if err = writePacket(conn, kind, body); err != nil {
		return
	}
	err = c.quiet(func() (e error) { got, answer, e = readPacket(conn); return })
	return
}

// events: nothing the camera tells by itself is needed, but it has to be read, and answered when
// it asks whether anyone is there.
func (c *camera) events() {
	for {
		kind, _, err := readPacket(c.evt)
		if err != nil {
			c.Close()
			return
		}
		if kind == pktProbe {
			writePacket(c.evt, pktProbeAnswer, nil)
		}
	}
}

// ask does one operation and answers the data that came with it.
func (c *camera) ask(ctx context.Context, op uint16, params ...uint32) ([]byte, error) {
	if c.broken != nil {
		return nil, c.broken
	}
	stop := context.AfterFunc(ctx, c.Close)
	defer stop()
	data, err := c.askNow(op, params)
	if err != nil && !isAnswer(err, answerOf(err)) {
		// Not an answer but a connection that broke: nothing more can be asked on it.
		if ctx.Err() != nil {
			err = ctx.Err()
		}
		c.broken = err
		c.Close()
	}
	return data, err
}

func answerOf(err error) uint16 {
	var p *ptpError
	if errors.As(err, &p) {
		return p.code
	}
	return 0
}

func (c *camera) askNow(op uint16, params []uint32) ([]byte, error) {
	number := uint32(0)
	if op == opOpenSession {
		c.last = 0 // (the counting begins with it)
	} else {
		c.last++
		number = c.last
	}
	b := binary.LittleEndian.AppendUint32(nil, 1) // (no data goes to the camera)
	b = binary.LittleEndian.AppendUint16(b, op)
	b = binary.LittleEndian.AppendUint32(b, number)
	for _, p := range params {
		b = binary.LittleEndian.AppendUint32(b, p)
	}
	if err := writePacket(c.cmd, pktRequest, b); err != nil {
		return nil, err
	}
	var data bytes.Buffer
	for {
		var kind uint32
		var body []byte
		err := c.quiet(func() (e error) { kind, body, e = readPacket(c.cmd); return })
		if err != nil {
			return nil, err
		}
		switch kind {
		case pktStartData:
		case pktData, pktEndData:
			if len(body) < 4 || data.Len()+len(body) > maxPacket {
				return nil, errors.New("the camera sent something that can't be read")
			}
			data.Write(body[4:])
		case pktResponse:
			f := &fields{b: body}
			code, about := f.u16(), f.u32()
			if f.err != nil || about != number {
				return nil, errors.New("the camera answered something else than was asked")
			}
			if code != answerOK {
				return nil, &ptpError{op, code}
			}
			return data.Bytes(), nil
		case pktProbe:
			writePacket(c.cmd, pktProbeAnswer, nil)
		default:
			return nil, fmt.Errorf("the camera sent something unexpected (%d)", kind)
		}
	}
}

func readDeviceInfo(b []byte) (able map[uint16]bool, model string, err error) {
	f := &fields{b: b}
	f.u16()
	f.u32()
	f.u16()
	f.text()
	f.u16()
	able = map[uint16]bool{}
	for list := 0; list < 5; list++ { // operations, events, properties, two of formats
		for n := f.u32(); n > 0 && f.err == nil; n-- {
			if v := f.u16(); list == 0 {
				able[v] = true
			}
		}
	}
	f.text() // (who made it)
	model = f.text()
	if f.err != nil {
		return nil, "", errors.New("the camera didn't say what it is")
	}
	return able, model, nil
}

// OnlyToComputer: whether a photo taken while a computer is connected would NOT be saved on the
// card ("Destination Only" in the camera's Remote Shoot Setting). Then this program must not stay
// connected: nobody would have that photo.
func (c *camera) OnlyToComputer(ctx context.Context) (bool, error) {
	b, err := c.ask(ctx, opProperty, uint32(propSaveTo))
	if err != nil {
		return false, err
	}
	f := &fields{b: b}
	code, kind := f.u16(), f.u16()
	f.u16() // (whether it can be changed, whether it is in use)
	f.u16() // (what it is by default)
	now := f.u16()
	if f.err != nil || code != propSaveTo || kind != 4 {
		return false, errors.New("the camera's save setting can't be read")
	}
	return now == saveToHost, nil
}

// cardFile is one file on the card. A shot in RAW and JPEG is one content with two of them.
type cardFile struct {
	content, file uint32
	Path          string // "A:/DCIM/100MSDCF/DSC00001.JPG"
	Name          string
	Size          uint64
	Taken         time.Time
	Beside        []string // names of the other files of the same shot
}

// Key is what this file is known by, also after the card was emptied and the counting began anew.
func (f cardFile) Key() string { return fmt.Sprintf("%s|%d|%d", f.Path, f.Taken.UnixMilli(), f.Size) }

func cardError(err error) error {
	if isAnswer(err, answerNotSupported, answerBusy) {
		return errCardBusy
	}
	return err
}

const slot = 1

// Files lists everything on the card, oldest first. missed: how many shots the camera says there
// are beyond those it listed.
func (c *camera) Files(ctx context.Context) (all []cardFile, missed int, err error) {
	b, err := c.ask(ctx, opDates, slot)
	if isAnswer(err, answerBadParameter, answerNoStore) {
		return nil, 0, errNoCard
	} else if err != nil {
		return nil, 0, cardError(err)
	}
	f := &fields{b: b}
	n := f.u32()
	if f.err != nil {
		return nil, 0, errors.New("the camera's list can't be read")
	} else if n == 0 {
		return nil, 0, nil // (and an empty card must not be asked for its list)
	}
	seen := map[uint32]bool{}
	for from := uint64(0); ; {
		b, err := c.ask(ctx, opContents, uint32(from), uint32(from>>32), pageSize, slot, 0)
		if err != nil {
			return nil, 0, cardError(err)
		}
		shots, err := readContents(b)
		if err != nil {
			return nil, 0, err
		}
		for _, s := range shots {
			if !seen[s.content] {
				seen[s.content] = true
				all = append(all, s.files...)
			}
		}
		if len(shots) < pageSize {
			return all, max(0, int(n)-len(seen)), nil
		}
		// A page is what was made after a moment. In a burst several shots have the same one, and
		// the page may end between them: so the next begins after the last moment before that, and
		// has those again. (That way it is never asked for a page with nothing in it, either.)
		last, next := shots[len(shots)-1].made, uint64(0)
		for _, s := range shots {
			if s.made < last {
				next = max(next, s.made)
			}
		}
		if next <= from {
			next = last
		}
		if next <= from {
			return nil, 0, errors.New("the camera's list doesn't go on")
		}
		from = next
	}
}

type cardShot struct {
	content uint32
	made    uint64
	files   []cardFile
}

// readContents reads one page of the list.
func readContents(b []byte) (shots []cardShot, err error) {
	bad := errors.New("the camera's list can't be read")
	if len(b) < listStart+4 {
		return nil, bad
	}
	f := &fields{b: b[listStart:]}
	n := f.u32()
	for i := uint32(0); i < n && f.err == nil; i++ {
		f.u32() // (a photo or a video)
		content := f.u32()
		f.take(5 * 4)
		made := f.u64()
		f.take(3 * 8)
		f.take(3 * 4)
		f.take(uint64(f.u32())) // (marks in a video)
		var shot []cardFile
		for k := f.u32(); k > 0 && f.err == nil; k-- {
			one := cardFile{content: content, file: f.u32() & 0xFFFF, Taken: time.UnixMilli(int64(made)).UTC()}
			one.Path = strings.TrimRight(string(f.take(uint64(f.u32()))), "\x00")
			one.Name = one.Path[strings.LastIndexAny(one.Path, "/\\")+1:]
			f.u32()
			one.Size = f.u64()
			f.take(32)
			for _, size := range []uint64{8, 76, 16} { // about a picture, a video, its sound
				if f.u32() != 0 {
					f.take(size)
				}
			}
			shot = append(shot, one)
		}
		for i := range shot {
			for j := range shot {
				if i != j {
					shot[i].Beside = append(shot[i].Beside, shot[j].Name)
				}
			}
		}
		shots = append(shots, cardShot{content, made, shot})
	}
	if f.err != nil {
		return nil, bad
	}
	return shots, nil
}

// Part reads a part of a file: all of it that was asked for, or an error.
func (c *camera) Part(ctx context.Context, one cardFile, at uint64) ([]byte, error) {
	want := min(uint64(partSize), one.Size-at)
	ask := uint32(want)
	if at+want >= one.Size {
		ask |= 1 << 31 // (the camera is told that this is the end of it)
	}
	b, err := c.ask(ctx, opData, one.content, slot<<24|one.file, uint32(at), uint32(at>>32), ask)
	if err != nil {
		return nil, cardError(err)
	}
	if uint64(len(b)) != want {
		return nil, fmt.Errorf("the camera sent %d bytes of %d", len(b), want)
	}
	return b, nil
}
