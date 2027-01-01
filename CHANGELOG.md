# Changelog

All notable changes to media-optimizer are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **A notification when a run or a preview has finished:** switch on **Notification** above the start button, and
  your browser tells you while you do something else. For that, media-optimizer's page now keeps the same address
  from one start to the next.

### Fixed

- A run stopped right after its start is shown as stopped. The page said it had ended with exit code -2.

## [1.3.1] — 2027-01-01

### Changed

- **The German is easier to read:** plainer sentences instead of word-for-word translations, the same words as in
  keepbest and lyrembed, and „du“ instead of „Sie“.

## [1.3.0] — 2027-01-01

### Added

- **media-optimizer speaks German**: the page, the login page of server mode, the messages in the terminal
  and the app-menu entry. It follows the system's language, in server mode each browser's. The new setting
  `language` chooses English or German instead.
- **Convert single files:** *Choose files* beside a folder on the page lists its files with a checkbox
  each, and says which ones would be skipped and why. Without the page, `--files-from FILE` takes a list.
- **Presets for pictures and videos**, at the top of the form and as `--image-preset` and `--video-preset`:
  *Film* keeps film grain, *Animation* suits cartoons, *High quality* and *Small* say it themselves, and
  *For sharing* turns pictures into WebP. Every setting can still be changed afterwards.
- Two settings for videos encoded on the CPU: `cpu_tune` (`--tune`) for film grain or animation, and
  `cpu_10bit` (`--cpu-10bit`) against bands in skies and dark scenes.
- **A `Dockerfile` for server mode**: build media-optimizer's container image yourself, with ffmpeg 9 and
  the driver for AMD graphics. See *In a container* in `docs/SERVER.md`.
- **Server mode can clean up the trash by itself:** with `--trash-days 30`, files that have been in the
  trash for more than 30 days are deleted for good. Without the option nothing is, as before. The Trash
  view says whether it is on.
- **Server mode can use the NAS's own recycle bin:** with `--recycle-bin`, originals go to the folder
  `#recycle` of their share on a UGREEN NAS instead of a trash folder the NAS doesn't know. See
  `docs/SERVER.md`.

### Fixed

- **Videos aren't checked again because of `asm` in `cpu_x265_params`:** it only changes the speed, yet
  adding or removing it made every cached video count as new, also when two computers with different
  settings work on the same folder. Existing caches stay valid.
- **An original no longer goes for another file's result:** of `photo.jpg` and `photo.png` saved at the
  same moment, one whose own result was gone could be deleted by `--force-delete`, because the other's
  result has the same name and time. The caches now say which file a result was made from. Without such an
  entry, the two have to show the same picture.
- The second of two such pictures is converted in a later run too. Once the first one had been converted
  and removed, it counted as done.
- `verify --fix` goes by the same entries, so it no longer deletes a result because another video has its
  name and time.
- **Subfolders left out on the page stay left out** when you then choose another target folder or save
  defaults. Before, all were ticked again, so a run converted them too.
- **Server mode:** *Restore* never replaces a file that appears under the old name at the same moment.
- A video's progress no longer starts with a negative percentage when the computer is busy.

## [1.2.1] — 2026-12-27

### Fixed

- **A stopped run no longer goes on with another target than the one given:** `-y SOURCE TARGET`
  after a run stopped in place went on in place and removed the originals. It now stops, names both
  targets and asks for `--reset`; the same goes for `--no-delete` when the stopped run removes
  originals.
- **Folders typed on the page count before a run can start:** *Start* used the folders applied last,
  so with a target typed but not applied the run converted in place. It now waits for *Use these
  folders*.
- **`verify --fix` no longer deletes a result it compared with the wrong video:** when `a.mov` was
  gone, `a.webm` beside it counted as the original of `a.mp4`. The modification time must match now,
  otherwise the file is only named.
- **`verify -n` is a dry run:** with `--fix` it deleted the broken results. It now names them and
  writes nothing, no list either.
- **A file that changes while it's converted is kept:** a picture saved again or a video still being
  copied was removed although its result had the old content. It now counts as failed and is
  converted on the next run.
- **Damaged clips and GIFs are kept:** of a clip or a GIF that was cut off, the AVIF or WebP held
  only the readable part, and the original was removed. The result's runtime is checked now, and
  what ffmpeg reports about the source.
- A video named `.gif` is left alone. With AVIF as the target for GIFs it was converted without its
  sound.
- **Videos from an iPhone keep their place, model and local time:** an MP4 made from a MOV lost
  them, because ffmpeg leaves out tags under Apple's own names.
- **Videos with several video tracks are left alone:** only the first track was converted, and the
  original with the others was removed. They are named instead.
- **Animated PNGs stay animated:** with WebP as the target, only their first frame was kept. They are
  left alone now; JPEG XL keeps every frame.
- **`--force-delete` checks the list of originals the trash refused:** it deleted every file an
  earlier run had listed, even when its result was gone or the original had been edited since.
- **Stopping the program from outside also stops its run:** a service manager or a container that
  told only the page's server to end left the run going, which was killed after two minutes
  without saving its state.
- Server mode: the log and the file journal can't be set to a place outside `--root` from the page
  any more. A large file named as the log there was renamed and written anew.
- `--verify-deep` no longer fails grey pictures.
- **Recordings without a stated runtime are checked too:** the picture of a video from an unfinished
  recording was not compared, and that counted as passed.
- A run on a folder no longer removes the unfinished files of another run on one of its subfolders,
  or on a folder above it.
- A run that was killed no longer blocks its folder when another program got its process number.
- A run whose output is no longer read (`| head`) stops as with Ctrl+C. Until now it went on, counted
  every file as failed and left the originals beside their results.
- A folder in an unknown home (`~name`), a target that can't be created and a config file that isn't
  UTF-8 get a message instead of a Python traceback.
- The result of a file only you can read is no longer readable for others.
- The page's error messages stay for 20 seconds or until the next action works. They went away after
  a few seconds at most.
- `clips --help` names the right default for `--crf-retry`: 0, no second attempt.
- Files whose names the terminal's encoding can't show are converted like others. They counted as
  failed, and the original stayed beside its result.
- **Two different pictures with one name and one time are both converted:** of `photo.jpg` and
  `photo.png` saved at the same moment, the second counted as converted already and was missing in
  the target folder without a word.
- **Motion photos keep their video:** with WebP as the target it was lost. They are left alone there,
  and with JPEG XL when the video is too large for `cjxl`, instead of failing on every run.
- A clip in which nothing moves is left alone when clips become WebPs: it was replaced by a still
  picture without a runtime.
- A request the page's server refused (for example one too large) now gets its answer instead of
  a network error while the client is still sending it, and a request with an invalid length is
  refused instead of keeping the server waiting.

## [1.2.0] — 2026-12-05

### Added

- **Moved folders keep their caches:** after you move or copy a folder to another place (another
  disk, a renamed mount), its files are recognised by name, size and modification time, so videos
  and pictures that were discarded as larger or already handled are not checked again. Copy with
  `cp -a` or `rsync -a` so the modification times stay.

## [1.1.0] — 2026-12-02

### Added

- **Server mode** (`run --listen ADDRESS:PORT`): the page for the other devices at home, for
  example from a container on a NAS that holds your pictures. Always behind a login (a reverse
  proxy's or media-optimizer's own password), only inside `--root`; a run goes on without the
  page. A **Trash** view brings back what was moved to the trash there, or deletes it for good,
  also from shares mounted below `--root` (each has its own trash).

## [1.0.1] — 2026-11-14

### Added

- **Fedora Silverblue, Bluefin and other image-based systems:** media-optimizer runs in a toolbox
  or distrobox too: its app menu entry starts it in the container, and the page opens in the
  host's browser. The README's section for these systems covers both ways.

### Fixed

- The README's command for swapping in RPM Fusion's ffmpeg on Silverblue names every library it
  replaces; the GPU driver hint uses `rpm-ostree` on an image-based system.

## [1.0.0] — 2026-11-11

The first release. media-optimizer converts pictures, GIFs and videos to more efficient formats
(JPEG XL, WebP, animated WebP or AVIF, HEVC) and checks every result against its original before
the original goes. `media-optimizer DIR` asks for the settings on a page in the browser and shows
the run there; `-y`, the single stages and `verify` run in the terminal for scripts and timers.

### Features

- **Images.** JPEG becomes JPEG XL bit-exactly (`djxl` gives back the original file), PNG becomes
  JPEG XL losslessly or with a quality setting, with lossless WebP as the fallback; `--target webp`
  writes WebP instead. The real file type decides, not the extension.
- **GIFs and short clips.** GIFs become lossless animated WebP (or AVIF); short, silent videos
  become looping AVIF or WebP animations (`clips`).
- **Video.** Re-encodes to HEVC on the GPU (VAAPI, Vulkan) and the CPU (libx265) at the same time,
  after probe slices show it saves enough; already efficient codecs are skipped, and a GPU failure
  moves the file to the CPU.
- **Checked before anything is deleted.** Every result is written to a temporary file, checked
  (readable; for videos the runtime and a picture comparison) and only then moved into place,
  never over an existing file. Originals go to the trash, and a suspicious or salvaged video keeps
  its original.
- **In place or into a target folder.** Results next to the sources, or in a mirrored folder tree;
  with a target folder the source is never changed.
- **Resumable, and quick the next time.** Ctrl+C, SIGTERM or closing the page saves the run with
  its settings; the next start offers to resume. Each stage caches the files that need no work, as
  long as the file and the settings that matter are unchanged.
- **The page.** The folder picker, the subfolders as a tree with counts (files earlier runs handled
  are marked), the run's settings, *Defaults* saved to the config file, then the run from top to
  bottom with a section per stage, the reasons files were left alone, a summary and the log. A run
  can go on in the background and ends with a desktop notification.
- **Dry run.** `-n` shows what would happen without writing anything; the page then offers the same
  run for real.
- **`verify` and `gpu-selftest`.** Check finished video outputs against their originals and
  regenerate broken ones; find out which GPU options give a usable picture on this computer.
- **`media-optimizer-webp`.** Finds animated WebPs made from GIFs and turns them into AVIF, and
  lists WebPs labelled animated that aren't.
- **Works with keepbest and picktag.** keepbest hands its tab and folder choice over and shows the
  run's numbers next to its own (`--results`); a file journal tells picktag which file became
  which. `--events` gives other programs the run's progress.
- **Settings** in a JSON config file, as `MO_*` environment variables, as options or on the page,
  all checked by the same rules.
- **Updates and the app menu.** The page offers a newer release and installs it with pipx;
  `--install-desktop-entry` adds media-optimizer to the app menu.
- **Install** with `pipx install git+https://github.com/sobakah/media-optimizer.git`; needs Python
  3.10 or newer, ffmpeg, cjxl, cwebp and gif2webp (exiftool optional).

[Unreleased]: https://github.com/sobakah/media-optimizer/compare/1.3.1...HEAD
[1.3.1]: https://github.com/sobakah/media-optimizer/compare/1.3.0...1.3.1
[1.3.0]: https://github.com/sobakah/media-optimizer/compare/1.2.1...1.3.0
[1.2.1]: https://github.com/sobakah/media-optimizer/compare/1.2.0...1.2.1
[1.2.0]: https://github.com/sobakah/media-optimizer/compare/1.1.0...1.2.0
[1.1.0]: https://github.com/sobakah/media-optimizer/compare/1.0.1...1.1.0
[1.0.1]: https://github.com/sobakah/media-optimizer/compare/1.0.0...1.0.1
[1.0.0]: https://github.com/sobakah/media-optimizer/releases/tag/1.0.0
