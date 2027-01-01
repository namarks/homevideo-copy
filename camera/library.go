//go:build camera_library

package main

// The helper as a library, for an iPhone, where an app can't start a program: the app gives it two
// ends of pipes in place of the program's input and output. See make-library.sh.

import "C"

import (
	"io"
	"log"
	"os"
	"os/signal"
	"syscall"
)

// FromCameraHelper works until its input ends, and closes both when it is done. 0: all went well.
//
//export FromCameraHelper
func FromCameraHelper(in, out C.int) C.int {
	signal.Ignore(syscall.SIGPIPE) // (the app may close its ends first)
	r, w := os.NewFile(uintptr(in), "in"), os.NewFile(uintptr(out), "out")
	defer r.Close()
	defer w.Close()
	if err := helper(r, w, nil); err != nil {
		log.Print(err)
		io.WriteString(w, "{}\n") // (an app that waits for a line hears that there are no more)
		return 1
	}
	return 0
}
