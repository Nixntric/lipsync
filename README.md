# Caerulea

Live, microphone-driven lip sync for a 2D avatar on Linux. Talk into your mic
and Caerulea shows the matching mouth image in a preview window that you can
capture in OBS (or anything else) for streaming, calls or recording.

No scripts, timelines or speech recognition: every 16 ms frame of audio is
analysed directly, so the mouth keeps up with you in real time.

![Caerulea main window](docs/main-window.png)

## Mouth shapes

Caerulea picks one of eight classic mouth shapes:

| Shape | Sounds | How it's detected |
|---|---|---|
| `rest` | silence | below the loudness gate |
| `MBP` | m, b, p / closing | just after you stop voicing |
| `AI` | ah, cat, I | vowel formants |
| `E` | ee, bed | vowel formants |
| `O` | oh, law | vowel formants |
| `U` | oo, w | vowel formants |
| `FV` | f, v, th | soft hiss |
| `etc` | s, sh, t, k… | strong hiss |

Vowels are told apart by their first two formants (F1/F2), estimated with
linear predictive coding (LPC) and matched to the nearest calibrated vowel.
A short majority vote smooths out flicker, and silence always takes effect
instantly so the mouth closes the moment you stop.

## Install

Linux with **PipeWire** (the default on current Ubuntu, Fedora and others) and Python 3.10+.

```bash
git clone https://github.com/Nixntric/caerulea.git ~/Apps/caerulea
cd ~/Apps/caerulea
./install.sh
```

The installer checks for `pw-record`, `wpctl` and Tk (offering to `apt install`
them if missing), creates a Python venv with NumPy, SciPy and Pillow, and adds
**Caerulea** to your app menu. You can also start it with `./run.sh`.

## Usage

1. **Pick your microphone** from the dropdown (the mic starts automatically).
2. **Set Sensitivity** so the bar crosses the *gate* line only when you speak.
3. **Calibrate vowels** (optional, recommended): press and hold each button
   while saying the sound ("aah", "eee", "ohh", "ooo"), and release it. This
   tunes vowel detection to your voice. *Reset* restores typical adult values.
4. **Choose your images**: click a tile to pick an image for that shape, or
   use *Load folder…* with a folder of images named after the shapes
   (`rest.png`, `MBP.png`, `AI.png`, `E.png`, `O.png`, `U.png`, `FV.png`,
   `etc.png`; also `.jpg`, `.gif`, `.webp`, `.bmp`). Right-click a tile to
   preview it. *Reset to placeholders* brings back the built-in mouths.
5. **Show preview** opens the avatar window. Capture it in OBS with a *Window
   Capture* source. Turn on **Green screen** to key out the background, or
   **Caption** to show the detected shape name (handy while tuning).

**Smoothing** trades responsiveness for stability: higher values flicker less
but react a little later.

Settings (images, calibration, mic, options) are saved to
`~/.config/caerulea/settings.json` when you close the app.

## Uninstall

```bash
./uninstall.sh   # removes the app-menu entry
```

Then delete this folder and `~/.config/caerulea` if you want them gone.

## Licence

MIT, see `LICENSE`.
