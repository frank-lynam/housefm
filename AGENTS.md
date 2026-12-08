# Working on housefm

- **What it is:** a LAN web app (phone-first) that plays music to the house's speaker zones. Local only: no
  internet, no accounts: one house password, then anyone with it can use it, like a stereo's remote.
- **Zones are channels of one card**, not mixer switches: `audio.Mixer` spreads the source's stereo over each zone's
  channels at that zone's volume (gliding, so no clicks) and writes one multichannel stream (`output_command`:
  `aplay` on an ALSA surround device, `pw-cat`, or `null` for tests, paced to real time). The old app
  (github.com/frank-lynam/famp) muted channels with amixer instead.
- **Sources** are `audio.Source` subclasses (`block()` -> stereo float, `label`, `settings()`, `change()`):
  `DuskSource` and `youtube.YouTubeSource` (ytmusicapi to search, yt-dlp + node for streams, ffmpeg to decode;
  a queue with radio, repeat and resumable pause) and `files.FileSource` (the same queue over a folder:
  `Library` browses it, paths never leave the root). The server keeps them all and switches the mixer between them. Tabs in the app only change the view: playing something switches the source.
- **The app** is `ui.html` (one page, no build, vanilla JS) over `server.py` (stdlib `ThreadingHTTPServer`: a JSON
  API, `/api/events` server-sent events so every phone stays in sync). Settings live in
  `~/.config/housefm/config.json` (`HOUSEFM_CONFIG` overrides).
- **Audio access:** it must run as an account in the `audio` group, and that account's PipeWire mustn't hold the
  card (or choose the PipeWire output). The machine has no local login, so nobody gets sound by default.
- **Git only, no PyPI:** a custom deployment for one house. GitHub `frank-lynam/housefm` (formerly famp; its
  history is kept under ours), remote `origin` via the `github-housefm` SSH alias. Commit and push finished work.
- **A password** (`~/.config/housefm/password`, made on first start): `/api/login` trades it for a token sent as
  `Authorization: Bearer` (no cookies: the portal's `/house/` passes only that header through), so the page reads
  the event stream with fetch, not EventSource.
- **Tests:** `python3 tests/test_housefm.py` (no sound card: the `null` output). For the UI, two emulated phones
  with real taps against a server on a scratch config.
