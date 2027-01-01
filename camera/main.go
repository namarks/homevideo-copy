// From Camera: photos from a Sony camera to the family site, by themselves, through a computer
// that is on the same Wi-Fi as the camera. See README.md.
package main

import (
	"bytes"
	"context"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"syscall"
	"time"
)

const pageHost = "127.0.0.1:48731"

// What macOS calls the part that keeps running, and which version this is: the app says both in
// its Info.plist, beside the program.
var label, version = about()

func about() (string, string) {
	label, version := "local.homevideo.from-camera", "dev"
	if program, err := os.Executable(); err == nil {
		if program, err = filepath.EvalSymlinks(program); err == nil {
			b, _ := os.ReadFile(filepath.Join(filepath.Dir(program), "..", "Info.plist"))
			if m := regexp.MustCompile(`<key>CFBundleIdentifier</key>\s*<string>([\w.-]+)</string>`).FindSubmatch(b); m != nil {
				label = string(m[1])
			}
			if m := regexp.MustCompile(`<key>CFBundleShortVersionString</key>\s*<string>([\w.-]+)</string>`).FindSubmatch(b); m != nil {
				version = string(m[1])
			}
		}
	}
	return label, version
}

func main() {
	what := "open"
	if len(os.Args) > 1 {
		what = os.Args[1]
	}
	var err error
	switch what {
	case "run":
		err = run()
	case "open":
		err = open()
	case "off":
		err = off()
	case "helper":
		signal.Ignore(syscall.SIGPIPE) // (the app may go first)
		err = helper(os.Stdin, os.Stdout, nil)
	case "version":
		fmt.Println(version)
	default:
		err = errors.New("from-camera [open | run | off | helper | version]")
	}
	if err != nil {
		if what == "open" && runtime.GOOS == "darwin" { // (opened from the Finder: nobody sees the log)
			exec.Command("/usr/bin/osascript", "-e", "on run a", "-e", `display alert "From Camera couldn't start" message (item 1 of a)`,
				"-e", "end run", err.Error()).Run()
		}
		log.Fatal(err)
	}
}

func folders() (dir, photos string, err error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return "", "", err
	}
	dir, photos = filepath.Join(home, ".local", "share", "from-camera"), filepath.Join(home, "Pictures", "From Camera")
	if runtime.GOOS == "darwin" {
		dir = filepath.Join(home, "Library", "Application Support", "From Camera")
	}
	if d := os.Getenv("FROM_CAMERA_DIR"); d != "" {
		dir, photos = filepath.Join(d, "settings"), filepath.Join(d, "photos")
	}
	return dir, photos, nil
}

// run is the part that stays: it watches for the camera, sends, and shows the page.
func run() error {
	l, host, err := listen()
	if err != nil {
		return fmt.Errorf("it is running already, or something else has its place: %w", err)
	}
	dir, photos, err := folders()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(photos, 0o755); err != nil {
		return err
	}
	s, err := openStore(dir, photos)
	if err != nil {
		return err
	}
	c := newCollector(s, openSecrets(dir))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go c.cameraLoop(ctx)
	go c.siteLoop(ctx)
	srv := &http.Server{Handler: newPage(c, host), ReadHeaderTimeout: 10 * time.Second}
	context.AfterFunc(ctx, func() { srv.Close() })
	log.Printf("from-camera %s: http://%s/", version, host)
	if err := srv.Serve(l); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

// ---- on a Mac --------------------------------------------------------------------------
// Opened like any app, this starts the part that stays (now and at every login) and shows its page.

func agentFile() (string, error) {
	home, err := os.UserHomeDir()
	return filepath.Join(home, "Library", "LaunchAgents", label+".plist"), err
}

func agent(program, logs, bundle string) []byte {
	esc := func(s string) string {
		var b bytes.Buffer
		xml.EscapeText(&b, []byte(s))
		return b.String()
	}
	return []byte(`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>` + esc(label) + `</string>
<key>ProgramArguments</key><array><string>` + esc(program) + `</string><string>run</string></array>
<key>AssociatedBundleIdentifiers</key><string>` + esc(bundle) + `</string>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>ThrottleInterval</key><integer>30</integer>
<key>LowPriorityIO</key><true/>
<key>StandardOutPath</key><string>` + esc(logs) + `</string>
<key>StandardErrorPath</key><string>` + esc(logs) + `</string>
</dict></plist>
`)
}

func running() bool {
	client := &http.Client{Timeout: 2 * time.Second}
	res, err := client.Get("http://" + pageHost + "/is-it-you")
	if err != nil {
		return false
	}
	defer res.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(res.Body, 100))
	return string(b) == "from-camera "+version // (an older one has to make way)
}

func open() error {
	if runtime.GOOS != "darwin" {
		fmt.Println("Start it with: from-camera run")
		return nil
	}
	program, err := os.Executable()
	if err != nil {
		return err
	}
	if program, err = filepath.EvalSymlinks(program); err != nil {
		return err
	}
	if strings.Contains(program, "/AppTranslocation/") || strings.HasPrefix(program, "/Volumes/") {
		return errors.New("move the app to Applications first")
	}
	file, err := agentFile()
	if err != nil {
		return err
	}
	home, _ := os.UserHomeDir()
	logs := filepath.Join(home, "Library", "Logs", "From Camera.log")
	want := agent(program, logs, label)
	have, _ := os.ReadFile(file)
	domain := fmt.Sprintf("gui/%d", os.Getuid())
	if !bytes.Equal(have, want) || !running() {
		if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(file, want, 0o644); err != nil {
			return err
		}
		exec.Command("/bin/launchctl", "bootout", domain+"/"+label).Run()
		var out []byte
		for range 10 { // (it takes a moment until the old one is gone)
			if out, err = exec.Command("/bin/launchctl", "bootstrap", domain, file).CombinedOutput(); err == nil {
				break
			}
			time.Sleep(500 * time.Millisecond)
		}
		if err != nil {
			return fmt.Errorf("macOS didn't start it: %s", out)
		}
	}
	for range 40 {
		if running() {
			break
		}
		time.Sleep(250 * time.Millisecond)
	}
	return exec.Command("/usr/bin/open", "http://"+pageHost+"/").Run()
}

// off: it doesn't run any more, now or at the next login. What it knows and the photos stay.
func off() error {
	file, err := agentFile()
	if err != nil || runtime.GOOS != "darwin" {
		return err
	}
	exec.Command("/bin/launchctl", "bootout", fmt.Sprintf("gui/%d/%s", os.Getuid(), label)).Run()
	if err := os.Remove(file); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}
