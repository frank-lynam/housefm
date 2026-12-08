# housefm

The house's speakers, from your phone. Each set of speakers is a **zone** on its own channels of one sound card (the
inside amplifier on the front jack, the outside one on center/LFE, say), with its own on/off and volume. The music is
[duskfm](https://github.com/frank-lynam/duskfm) (lo-fi to synthwave, never the same twice), YouTube Music, or a
folder of music (and videos: their sound).

It's a custom deployment for one house, so it lives in git only (no PyPI):

```bash
git clone https://github.com/frank-lynam/housefm && cd housefm
pip install --user -e .     # brings duskfm (from PyPI) along
housefm                     # then open http://<this machine>:8050/ on your phone (add it to the home screen)
```

**A password** keeps it to the house: made on first start (long and random) in `~/.config/housefm/password`, readable
by its owner only. Each phone asks for it once and keeps a token (never the password). Change it by editing or
deleting the file and restarting: every phone signs in again. Wrong guesses wait two seconds each.

- **Speakers** (folded away at the bottom, so a scroll never nudges a volume; the summary says what's on): each zone
  on or off, its volume, and one slider for all of them. What's playing stays pinned at the top as you scroll.
- **duskfm:** its presets and seasons; the dials (lo-fi ↔ synthwave, energy, sheen, breath, drift, boost, rain) folded under "Tune it".
- **YouTube Music:** search songs, albums and playlists (or paste a YouTube link); tap to play now, + to queue.
  Radio carries on with similar songs when the queue runs out. Looking at a tab doesn't change what's playing:
  playing something does.
- **Files:** browse the music folder (`/mount/files`; `"files": {"root": ...}` in the config moves it); tap a file
  to play it as the queue, ▶ on a folder (or "Play all") to play the folder and the folders in it, + to queue a
  file. Audio and video files both (a video plays its sound).
- **Both queues:** ▶/❚❚ pauses and picks up where it left off; ⏮ and ⏭; **repeat** this song, or all (it loops
  what you last played: tap an album, repeat all, and it's that album over and over); **clear up next**; tap a song
  in the queue to jump to it.
- **Live everywhere:** change something on one phone and every other open phone shows it at once.
- **Setup** (⚙︎): pick the sound card and how many channels it has, play a chime on each channel to hear where it
  comes out, then give each zone its channels (and a name). Add zones for more amplifiers.

## YouTube Music

Searching uses `ytmusicapi`, and each track's audio comes through `yt-dlp` and `ffmpeg`: the machine needs
`ffmpeg` and a JavaScript runtime for yt-dlp (`node` or `deno`), and internet access. When YouTube changes something
and songs stop playing, the fix is nearly always `pip install --user -U yt-dlp` (the app says so when it sees it).
No account is needed; it plays what YouTube Music offers anyone.

## Sound access

It plays straight to the card through ALSA (`aplay` on its 5.1 device), so the account running it needs to be in
the `audio` group:

```bash
sudo usermod -aG audio THAT_USER
```

If that account also runs PipeWire, PipeWire will grab the card first. Either stop it for that account
(`systemctl --user mask --now pipewire.socket pipewire pipewire-pulse.socket pipewire-pulse wireplumber`), or choose
"PipeWire" under Setup → Through. If it can't open the card, the app says why, at the top.

## Running it all the time

`housefm.service` is a user service: copy it to `~/.config/systemd/user/`, then
`systemctl --user enable --now housefm`, and `sudo loginctl enable-linger THAT_USER` so it keeps running with
nobody logged in. Settings are kept in `~/.config/housefm/config.json`.

## Development

`python3 tests/test_housefm.py` checks the routing, the API, the live event stream and the chime, with no sound
card (the "nowhere" output plays into nothing at real-time pace).
