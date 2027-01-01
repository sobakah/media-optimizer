# Configuration and files

## The config file

media-optimizer reads `~/.config/media-optimizer/config.json`. It holds only the settings you changed; the rest keep their defaults.

```json
{ "png_mode": "lossy", "cpu_x265_params": "asm=avx512:aq-mode=3:no-sao=1" }
```

- [config.example.json](../config.example.json) lists every setting with its default and what it does. The page shows the same.
- **Defaults** on the page writes this file. It keeps the file's comments and other keys, and leaves the old file as `config.json.bak`.
- `--config FILE` or `MO_CONFIG=FILE` reads another file. From a checkout, `config.json` in the project folder comes first.
- Every setting can also be an environment variable: `MO_` and its name in capitals, as in `MO_MIN_SIZE_MB=0`.
- A wrong value stops the program with exit code 2 and a `[SETTING]` line, wherever the value came from.

**Notification** on the page isn't in the file: your browser remembers it, together with its permission. If several media-optimizers run at once, only the first has the address the browser knows, and the others ask anew.

Where a value comes from, the first one found wins:

1. the page's form, for this run
2. the command line
3. the environment
4. the config file
5. the default

## Language

The page and the messages in the terminal follow the system's language, in English or German. `language` chooses one instead: `en` or `de`.

- On the page, the setting is under **Defaults**. In server mode, each browser gets its own language unless the setting names one.
- `MO_LANGUAGE=en` gives English for one run, for example for a script that reads the terminal's output.
- `--help`, the log, the file journal and the exit codes are the same in every language.

## Settings that follow the mode

`delete_original` and `rename_inplace` are `null` unless you set them. With a target folder they are off, in place they are on. Any value you give, anywhere, counts instead.

## Folders and files

Subfolders are included. On the page you can leave some out in the folder tree, and with `-y` or a single stage, `--subfolders exclude` leaves out all of them. `--exclude-folder DIR` (or `exclude_folders`) leaves out one folder's own files, relative to the source; `.` is the source itself. A folder left out keeps its subfolders.

To convert only some files, choose them on the page under **Choose files**, or give `-y` or a single stage a list with `--files-from FILE`:

- One path per line, absolute or relative to the source. Lines starting with `#` are left out. A list separated by NUL characters works too, as `find -print0` writes it.
- The list replaces the choice of folders. Listed files that can't be converted are named and skipped.
- Everything else counts as usual: the minimum size for videos, and what earlier runs remember.
- A stopped run keeps its files when it goes on. With a list, media-optimizer doesn't resume a run that covers other files, and says so.

These are always skipped: the trash (`.Trash-*`, `$RECYCLE.BIN`, `#recycle`), NAS system folders (`@eaDir`, `#snapshot`), `System Volume Information` and `lost+found`. Hidden files and folders are skipped too, unless `include_hidden` is on.

## What earlier runs remember

Each stage remembers the files that need no work next time, so a run on a large library starts quickly.

- A file is looked at again when its size or modification time changes, or a setting that decided its outcome.
- Failures are never remembered.
- A folder you moved or copied keeps what was remembered about it. Copy with `cp -a` or `rsync -a`, which keep the modification time.
- `--no-cache`, or **Scan all files again** on the page, checks every file. `--no-cache-write` skips what is remembered but adds nothing.
- Deleting the files below costs time. media-optimizer then also has to tell by name, time and picture which original a result belongs to.

## Where files are kept

In the working folder (the target folder, or the source when in place), hidden:

| File | What it is |
|---|---|
| `.img_cache.txt`, `.gif_cache.txt`, `.clip_cache.txt`, `.video_conversion_cache.txt` | What each stage remembers, and which file each result was made from |
| `.img_stats.json` and the like | The counts of a run that was stopped |
| `.<stage>_pending_deletes.txt` | Originals the trash refused. They stay until a run of that stage with `--force-delete` deletes them, each only while its result is there and the original is unchanged |
| `.broken_videos.txt` | The originals of results `verify` found broken. `video --from-list auto` converts just these |
| `.video_suspect.txt` | Videos whose picture looked wrong |

In the state folder, `~/.local/state/media-optimizer/`:

| File | What it is |
|---|---|
| `state-….json` | The saved progress of a full run, one per source folder |
| `journal.jsonl` | The file journal for [other programs](INTERFACES.md#the-file-journal) |
| `media-optimizer.log` | The log, when installed. From a checkout it's in the project folder |
| `update.log` | pipx's output from the last update |

- Saved progress belongs to its source folder: a run on another folder neither resumes nor replaces it. A dry run never removes it.
- With `-y`, saved progress goes on only as the run it belongs to. Given another target, or `--no-delete` while the saved run removes originals, media-optimizer stops with exit code 1 and changes nothing: `media-optimizer -y` without folders resumes the most recent stopped run, `--reset` with the folders starts over.
- `XDG_CONFIG_HOME` and `XDG_STATE_HOME` are respected.
- Only one run at a time can work on a folder. A second one stops with `[BUSY]`.

## The log

Every run adds its settings, a line per converted, failed or discarded file, and a summary per stage. Skipped files get no line. Dry runs write no log.

- `log_file` (or `--log FILE`) moves it, `--no-log` turns it off.
- It's renamed to `media-optimizer.log.1` when a run starts and it's larger than `log_max_kb`.

## Hardware

- `asm=avx512` in `cpu_x265_params` makes CPU encodes faster on processors with full AVX-512, such as Zen 5. Leave it out on Zen 4 and on Intel processors that slow down for it. The videos come out the same either way, so the video cache is valid with and without it.
- Leave `cjxl_threads` at 1: every parallel `cjxl` would otherwise start a thread per core.
- `gpu-selftest` shows which graphics card settings work, see [When the graphics card fails](CONVERTING.md#when-the-graphics-card-fails).

## Runs on a timer

A systemd user service and timer convert an incoming folder every night:

```ini
# ~/.config/systemd/user/media-optimizer.service
[Unit]
Description=media-optimizer batch processing

[Service]
Type=oneshot
ExecStart=%h/.local/bin/media-optimizer --yes %h/Ingest %h/Optimized
```

```ini
# ~/.config/systemd/user/media-optimizer.timer
[Unit]
Description=Run media-optimizer nightly

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
systemctl --user enable --now media-optimizer.timer
loginctl enable-linger "$USER"    # also while you're not logged in
```

- If the target is on a network drive, add `ConditionPathIsMountPoint=` to `[Unit]`, so the run doesn't fill an empty folder.
- In a toolbox, start it through the container: `ExecStart=/usr/bin/toolbox run --container NAME %h/.local/bin/media-optimizer --yes …`.
