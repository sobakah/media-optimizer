# Interfaces for other programs

Four ways for a program to work with media-optimizer:

| Way | For |
|---|---|
| [The command line](#the-command-line) | opening the page on a folder, or a run without questions |
| [Progress](#progress---events) | showing a run while it goes on |
| [Results](#results---results) | showing a run's numbers when it has ended |
| [The file journal](#the-file-journal) | following which files were converted, renamed or removed |

## The command line

```bash
media-optimizer run FOLDER --no-browser --return-url URL --return-name NAME
```

- media-optimizer prints the line `media-optimizer is running at URL`. Open that address in the browser. It holds a secret that opens everything the page can do, so don't store it or pass it on.
- `--return-url` (a page on this computer) and `--return-name` turn the page's last button into **Back to NAME**.
- Settings go in as environment variables, `MO_` and the setting's name in capitals. A list is JSON: `MO_EXCLUDE_FOLDERS='["Raw", "."]'`.
- `--files-from FILE` (with `-y`) converts only the files listed there ([format](CONFIGURATION.md#folders-and-files)).
- `MO_CALLER=NAME` says which program started media-optimizer. The page then doesn't look for updates.
- The messages are in the program's [language](CONFIGURATION.md#language). The address line above is always English, as are all fields of the files below but the text of a message.
- `-y` runs without the page and never asks. So do the single stages and `verify`. Without `-y` or `--web`, a full run with neither a display nor a terminal stops with exit code 1.
- The process ends with the run's exit code. After a run in the background it waits up to 15 minutes for the page to be opened again.

keepbest uses all of these: it passes its folder choice as `MO_SUBFOLDERS` and `MO_EXCLUDE_FOLDERS`, and `--results`, to show the space both programs freed.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | Can't start, for example a folder another run is working on |
| 2 | A wrong option or setting |
| 3 | Some files failed, and their originals are kept. A full run goes on with the next stage |
| 130 | Stopped: Ctrl+C, SIGTERM, or the page was closed. Progress is saved |
| 255 | An encoder disappeared during the run, which stopped the batch |

## Progress: `--events`

`--events FILE` writes the run's progress to FILE while it goes on, one JSON object per line. Every line has `v` (1), `event` and `ts`.

- The file is replaced when the run starts. Dry runs write it too.
- What the terminal shows stays exactly the same.
- A problem writing the file changes nothing else.

| Event | Fields |
|---|---|
| `run_start` | `command`, `source`, `target`, `dry_run`, `pid` |
| `plan` | `stages`: for each, `stage`, `total` (candidates) and `done` (finished by an earlier, stopped run). Sent again when a stage is added |
| `stage_start` | `stage`, `total` (`null` when not counted beforehand) |
| `job_start` | a video encode: `stage`, `idx`, `total`, `src`, `encoder`, `reason` |
| `encode` | its progress, at most once a second: `stage`, `idx`, `src`, `encoder`, `percent`, `speed`, `eta` (seconds) |
| `file` | what the log line says: `stage`, `status` (`OK`, `ERROR`, `DISCARDED`, `SALVAGED` and others), `src`, `dest`, `before`, `after` |
| `done` | one per finished file: `stage`, `src`, `outcome`, `reason` |
| `message` | `level` (`error`, `warning`, `info`), `tag`, `text` (in the program's [language](CONFIGURATION.md#language)) |
| `stage_end` | `stage`, `code`, `counters` (the stage's summary) |
| `run_end` | `code`, the exit code |

`outcome` is one of `converted`, `skipped`, `cached`, `failed`, `discarded`, `conflict` and `dry`. `reason` says why a file stayed as it is, such as `existing`, `small` or `clip-long+sound`. For `cached`, it's what was remembered.

## Results: `--results`

`--results FILE` writes the run's numbers to FILE when it ends, as one JSON object. The file is replaced in one step.

- It's also written after a stop (exit code 130) and when some files failed. A run that never started writes nothing.
- What the terminal shows and the exit code stay the same.

| Field | Meaning |
|---|---|
| `v`, `program`, `version` | `1`, `"media-optimizer"`, the version |
| `code`, `dry_run` | the exit code, and whether it was a dry run |
| `source`, `target` | the folders. `target` is `null` in place |
| `stages` | one object per stage, see below |
| `converted`, `failed`, `before`, `after` | the sums over the stages |

Each stage has `stage`, `title`, `state`, `code`, `total`, `done`, `outcomes` (files per outcome, as in the events), `before` and `after` (bytes of the converted files) and `elapsed` (seconds). `state` is one of these:

- `done`
- `running`: the run stopped in this stage
- `waiting`: not reached
- `earlier`: finished by the stopped run that this one resumed

## The file journal

media-optimizer writes every converted, renamed, copied and removed file to `~/.local/state/media-optimizer/journal.jsonl`, one JSON object per line. A program that stores data by path, such as picktag's tags, can move it to the new file.

keepbest writes the same format. It's specified in picktag's [JOURNAL_SPEC.md](https://github.com/sobakah/picktag/blob/master/docs/JOURNAL_SPEC.md).

- media-optimizer writes the events `run_start`, `converted`, `renamed`, `copied`, `removed` and `run_end`.
- Read the events in order. In place, a video is `converted` to `name_h265.mp4`, its original `removed`, then the result `renamed` to `name.mp4`.
- `lossless` is `true` when every pixel stayed the same: JPEG or PNG to JPEG XL without loss, PNG to lossless WebP (up to 8 bits per channel), GIF to WebP.
- An original that the trash refused and a later run deleted has `kept: null`. Its `converted` event names the result.
- Dry runs, skipped, discarded and failed files write nothing.
- The file is only ever added to. `journal_file` in the [config](CONFIGURATION.md#the-config-file), or `--no-journal`, turns it off or moves it.
