# housefm

The house's speakers, from your phone. Each set of speakers is a **zone** on its own channels of one sound card (the
inside amplifier on the front jack, the outside one on center/LFE, say), with its own on/off and volume. The music
is [duskfm](https://github.com/frank-lynam/duskfm) for now (lo-fi to synthwave, never the same twice); a music
folder and YouTube Music are next.

It's a custom deployment for one house, so it lives in git only (no PyPI):

```bash
git clone https://github.com/frank-lynam/housefm && cd housefm
pip install --user -e .     # brings duskfm (from PyPI) along
housefm                     # then open http://<this machine>:8050/ on your phone (add it to the home screen)
```

- **Speakers:** each zone on or off, its volume, and one slider for all of them.
- **The music:** duskfm's presets, the lo-fi ↔ synthwave dial, energy, drift, boost and rain.
- **Live everywhere:** change something on one phone and every other open phone shows it at once.
- **Setup** (⚙︎): pick the sound card and how many channels it has, play a chime on each channel to hear where it
  comes out, then give each zone its channels (and a name). Add zones for more amplifiers.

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
