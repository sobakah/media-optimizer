<p align="center"><img src="media_optimizer/static/icon.svg" width="112" alt=""></p>

# media-optimizer

Converts pictures, GIFs and videos to formats that take less space, and checks every result before an original goes.

You choose the folder and the settings on a page in your browser that only your own computer can open, and watch the run there. Originals go to the trash, and a dry run shows everything before anything happens. The page and the terminal speak English and German.

## Features

**What it converts**

| Source | Result |
|---|---|
| JPEG | JPEG XL, which gives back the original file byte for byte |
| PNG | JPEG XL, lossless unless you choose a quality |
| GIF | animated WebP, lossless |
| Short silent videos (optional) | looping AVIF or WebP |
| Other videos | HEVC, on the graphics card or the CPU |

WebP can replace JPEG XL for pictures, and AVIF can replace WebP for GIFs. Videos that are already HEVC, VP9 or AV1 are left alone.

**Being careful**

- An original goes only after its result has been read back. For a video, the runtime and samples of the picture must match too.
- Originals go to the trash, so the space is freed once you empty it. If the trash fails, nothing is deleted, and the originals are listed.
- With a target folder, the source folder is never changed.
- A GIF, clip or video that comes out larger than its original is thrown away.

**Working through a large library**

- Stop at any time with Ctrl+C or **Stop**. The next start offers to go on where it stopped.
- Files that needed no work are remembered, so the next run skips them.
- Pictures use every core. Videos run two encodes on the graphics card and one on the CPU at the same time.

## Install

You need Python 3.10 or newer, pipx, ffmpeg and the JPEG XL and WebP tools.

```bash
sudo dnf install ffmpeg libjxl-utils libwebp-tools perl-Image-ExifTool pipx              # Fedora
sudo apt install ffmpeg libjxl-tools webp libimage-exiftool-perl pipx                    # Debian, Ubuntu
pipx install git+https://github.com/sobakah/media-optimizer.git
media-optimizer --install-desktop-entry     # optional: app menu, and Open With for folders
```

- exiftool is optional. It copies the metadata of PNG files.
- On Fedora, `ffmpeg` comes from RPM Fusion: Fedora's own `ffmpeg-free` has no HEVC encoder. AVIF needs `libsvtav1` or `libaom-av1` in ffmpeg.
- Missing programs are reported at the start.
- The page tells you about new versions and installs them when no run is going on. `pipx upgrade media-optimizer` works too.
- To install a certain release, add it to the address: `…/media-optimizer.git@1.2.0`. Updates keep it pinned.
- After installing it somewhere else, run `--install-desktop-entry` again. `--remove-desktop-entry` takes the entry away.

To run it from a checkout instead: `python3 -m pip install --user send2trash Pillow`, then `./run.py`.

### Fedora Silverblue, Bluefin and other image-based systems

media-optimizer runs on the host. The image has Python and ffmpeg, but not pipx, the JPEG XL and WebP tools or exiftool. Add them in one layer:

```bash
rpm-ostree install pipx libjxl-utils libwebp-tools perl-Image-ExifTool
systemctl reboot
pipx install git+https://github.com/sobakah/media-optimizer.git
```

The image's `ffmpeg-free` has no HEVC encoder, and it can't decode H.264 without `openh264`, which the image leaves out. Replace it with RPM Fusion's ffmpeg: install RPM Fusion's `rpmfusion-free-release` package with `rpm-ostree install`, restart, then:

```bash
rpm-ostree override remove ffmpeg-free libavcodec-free libavdevice-free libavfilter-free \
    libavformat-free libavutil-free libswresample-free libswscale-free --install ffmpeg
```

For encoding on an AMD or Intel graphics card, also `rpm-ostree install mesa-va-drivers-freeworld`.

media-optimizer also runs inside a toolbox or distrobox. Install the same packages in it, including RPM Fusion's `ffmpeg` and `mesa-va-drivers-freeworld`: the container brings its own video driver. The app menu entry made there starts media-optimizer in the container, and the page opens in the host's browser.

pipx installs into the home folder, which the host and its toolboxes share. keepbest starts media-optimizer, so install both on the host or both in the same toolbox.

## Use the page

```bash
media-optimizer ~/Pictures
```

1. Check the folders. **Write the results to** stays empty for *in place*: the results go next to the originals, which then go to the trash.
2. Untick the subfolders you want to leave out. The tree shows how many pictures and videos each one has, and how many earlier runs already handled. **Choose files** lists a folder's files, to convert only some of them.
3. Choose a preset for pictures and one for videos, such as **Film** or **Small**, and check the settings. For a first look, tick **Preview only (dry run)**.
4. Press **Start**. Each stage shows its progress, its newest files, and why files were left alone.
5. After a preview, **Run it for real** does the same with the same settings.

- **Defaults** in the header bar changes the settings for every later run. The form's own changes count for one run.
- **Stopping**: closing the tab stops the run like Ctrl+C. To let it go on, choose **Keep running in the background** first: a desktop notification says when it's done.
- **Notification**, above the start button: your browser tells you when a run or a preview has finished while you do something else.
- **Going on later**: open the same folder again and choose **Resume with its saved settings**, or **Start over with the settings below**.
- Without a display, media-optimizer prints the page's address instead of opening it.

## From a script

`-y` runs without the page, with the settings as they are. The single stages never ask either.

```bash
media-optimizer -y -n ~/Pictures                    # dry run
media-optimizer -y ~/Pictures                       # in place
media-optimizer -y ~/Pictures /mnt/archive --delete # into a target folder, originals to the trash
media-optimizer images ~/Pictures --target webp     # only the pictures
media-optimizer video ~/Films --video-preset film   # keep the film grain
media-optimizer -y ~/Pictures --files-from list.txt # only the files in a list
```

| Command | What it does |
|---|---|
| `run` (the default) | All stages: pictures, GIFs, short clips (with `--clips`), videos |
| `images`, `gifs`, `clips`, `video` | One stage |
| `verify SOURCE TARGET` | Checks videos converted earlier against their originals |
| `gpu-selftest FILE` | Tries which settings give the graphics card a usable picture |
| `media-optimizer-webp FOLDER` | A command of its own: finds animated WebPs that came from GIFs and converts them to AVIF |

`media-optimizer COMMAND --help` lists the options. How each stage works is in [docs/CONVERTING.md](docs/CONVERTING.md), and the exit codes are in [docs/INTERFACES.md](docs/INTERFACES.md#exit-codes). A run every night, with systemd, is in [docs/CONFIGURATION.md](docs/CONFIGURATION.md#runs-on-a-timer).

## Settings

The page shows every setting with what it does. Your defaults are kept in `~/.config/media-optimizer/config.json`. [docs/CONFIGURATION.md](docs/CONFIGURATION.md) explains the file and where media-optimizer keeps its other files.

## With other programs

- [keepbest](https://github.com/sobakah/keepbest) removes duplicate pictures and videos. At the end of its run it offers media-optimizer for the same folders, and shows both programs' savings together.
- [picktag](https://github.com/sobakah/picktag) tags pictures and videos. It reads which files media-optimizer converted, so a picture's tags follow it from `photo.png` to `photo.jxl`.

How a program of your own can start media-optimizer or follow its changes is in [docs/INTERFACES.md](docs/INTERFACES.md).

## Server mode

media-optimizer can run on a NAS that holds your pictures, so you can open its page from your other devices at home. It's always behind a login. [docs/SERVER.md](docs/SERVER.md) explains how to set it up, also in a container.

## Limits

- The picture comparison of videos is an estimate. A suspicious video is kept, and so is its original.
- Videos with long gaps between keyframes are predicted to shrink more than they do.
- Cover art and MKV attachments of videos are not carried over.
- A video with more than one video track, such as two camera angles, stays as it is and is named.
- A GIF converted to AVIF loses its transparency.
- A short clip loses its title and place. As an AVIF it keeps its date, as a WebP only the file's own date stays.
- GNOME's image viewer and thumbnails show animated AVIF as a still before glycin 2.2, and animated JPEG XL always. Choose WebP for short clips if that matters.
- The page's folder picker won't choose the home folder itself, the folders above it or system folders.
- Hidden folders, the trash and NAS system folders are skipped.

## License

MIT, see [LICENSE](LICENSE).
