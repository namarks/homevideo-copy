# From Camera

Photos from a Sony camera go to the family site by themselves, through a Mac that is on the same
Wi-Fi as the camera. Made for cameras whose menu has no FTP (the ILCE-6700).

```
camera  --Wi-Fi-->  this program, on a Mac  --internet-->  the site (POST /api/add, private)
```

It is an app without a window: opened once, it starts at every login and shows a page of its own
at `http://127.0.0.1:48731/`, where the site and the camera are set up. It then

1. looks for the camera on this computer's own network, by the fingerprint the camera shows (a whole
   network is only looked through where the camera was found before, or when somebody asks),
2. copies what is new on the card (`~/Pictures/From Camera`), newest first,
3. sends it to the site, and deletes its copy once the site has read the whole file back.

The two halves don't wait for each other: photos can be copied without internet, for instance on
the camera's own Wi-Fi, and are sent once there is some.

## Rules

- **The camera and its card are only read.** `ptp.go` has no operation that writes, deletes, takes
  a picture or changes a setting; the pretend camera in the tests fails on any other.
- An empty card is never asked for its list, and the list is asked for in one way only: other ways
  are known to hang the camera until it is switched off and on.
- The camera's password is sent only to the device with its fingerprint, and a refused one is not
  tried again by itself.
- With "Still Img. Save Dest." on "Destination Only" the program leaves at once: a photo taken
  while it is connected would be on no card.
- A copy on this computer goes only after the site's `finish`. Nothing is ever sent anywhere else.
- The camera's password and the site's session are in the login keychain; the site's password is
  not kept.

## What it can't do

- The camera has to be on, awake and on the same network. Many hotels keep devices apart; then the
  Mac joins the camera's own Wi-Fi (Wi-Fi Direct) for as long as the copying takes.
- Videos are off until chosen on its page: they are large. A RAW with a JPEG beside it is kept on
  the server, but isn't shown (`aside`, see AGENTS.md).

## Inside another app

`from-camera helper` is the same work for an app with its own screens and its own sign-in: Blooper
for the Mac has it inside. They talk in lines of JSON (`helper.go`); there is no page, no login
item and no use of the keychain, and the work ends when the app does.

`make-library.sh` makes the same helper as a library for an iPhone app, which can't start programs
(`library.go`). There it can also leave the sending to the app (`collect`): it then only copies,
and lets go of a file once the app says that the server has it.

## Building

`go test ./...` needs no camera; `page_smoke.js` walks through the page in a browser. `make-mac-app.sh` makes the app on a Mac (`BUNDLE_ID`, and
`SIGN_AS` for a certificate); `BINARY=` takes a program built elsewhere, such as the one that the
`camera` job of every pull request keeps. `from-camera off` takes it out of the login items.

How the camera is spoken to was learned from the notes of
[alpha2go](https://github.com/Knallli/alpha2go) (Apache-2.0); no code of it is in here. Not made or
endorsed by Sony.
