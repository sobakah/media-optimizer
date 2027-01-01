# How media-optimizer converts

A full run goes through the stages in this order: pictures, GIFs, short clips (only when chosen), videos. Each stage also runs on its own, as `media-optimizer images`, `gifs`, `clips` or `video`.

Every stage works the same way on each file:

1. It writes the result under a temporary name next to its final place.
2. It reads the result back and checks it. A video's runtime and picture are compared with the original.
3. It moves the result to its name. An existing file is never replaced.
4. Only then does the original go to the trash, if originals are to go.

A file that fails a check keeps its original. A result is always written under the name that fits its content, whatever the original's extension said.

## Presets

A preset fills in the settings for a use. On the page you can change each of them afterwards; on the command line, the other options count on top of `--image-preset` and `--video-preset`.

| Pictures | |
|---|---|
| `standard` | JPEG XL without loss |
| `share` | WebP, which every browser shows. JPEGs lose a little quality |
| `small` | JPEG XL. PNGs lose a little quality, JPEGs stay without loss |

| Videos | | Encoder |
|---|---|---|
| `standard` | Good quality at a good speed | graphics card or CPU, CRF 22 |
| `film` | Keeps film grain and fine texture, in 10 bit. Larger files | CPU, CRF 22, `slow`, tune `grain` |
| `animation` | Cartoons and anime: clean lines, and 10 bit against bands in even areas | CPU, CRF 20, `slow`, tune `animation` |
| `quality` | Hardly to be told from the original. Larger files | CPU, CRF 18, `slow` |
| `small` | Much smaller, with a visible loss | CPU, CRF 27, `medium` |

- The presets with `slow` take many hours for a film.
- Some older players and TVs can't play HEVC in 10 bit. Switch `cpu_10bit` off for them.
- `cpu_x265_params` belongs to the video presets. What you set there about the computer (`asm`, `pools`) stays.

## Pictures

- **JPEG** becomes JPEG XL without loss: `djxl` turns the result back into the original file, byte for byte.
- **PNG** becomes JPEG XL, lossless unless **PNG mode** is *lossy*. A PNG that `cjxl` can't read becomes a lossless WebP instead.
- **WebP** for everything (`--target webp`) re-encodes JPEGs with a loss, at **WebP quality**.
- **Misnamed files** (a PNG called `.jpg`) are converted by what they are. A WebP, JPEG XL or GIF with a picture's extension is only renamed. With a target folder it's copied there under the right name, and the source stays as it is.

A motion photo (a JPEG with a short video behind it, as phones take them) keeps its video as a JPEG XL. It's reported as `[UNSUPPORTED]` and kept when the video is larger than about 4 MB, which `cjxl` can't store, or with WebP as the target.

An animated PNG becomes an animated JPEG XL. With WebP as the target it's reported as `[UNSUPPORTED]` and kept, because `cwebp` takes only its first frame.

A larger result is kept unless `img_discard_if_larger` is on (`--discard-larger`).

CMYK and arithmetic-coded JPEGs are reported as `[UNSUPPORTED]` and kept, because `cjxl` can't read them. A damaged JPEG fails and is kept: converting its pixels would give an equally damaged, larger copy.

## GIFs

- A GIF becomes a lossless animated WebP.
- With `--target avif` it becomes an AVIF of about half the size, but with a loss and without transparency.
- A result that isn't smaller is thrown away, and the GIF stays.
- A GIF that is damaged or cut off counts as failed and stays.
- A photo called `.gif` is reported as `[UNSUPPORTED]` and kept. **Correct wrong file extensions** (`--preflight`) renames it first, in place. Unknown content counts as failed.

## Short clips

The clip stage turns short, silent videos into animations that loop like a GIF. It's off unless chosen (`--clips` in a full run). A video qualifies when it's shorter than 10 seconds (`--max-seconds`), has no sound, and uses a codec from `clip_source_codecs`. In a full run the video stage then leaves these clips alone.

| Format | GNOME's image viewer and thumbnails | Size |
|---|---|---|
| AVIF (the default) | a still before glycin 2.2, plays from 2.2 on | usually smaller than the source |
| WebP (`--format webp`) | plays | often larger than the source |

Browsers play both. A result that isn't smaller gets one more try at a lower quality (WebP only, unless `avif_crf_retry` is set), and is then thrown away unless `--keep-larger` keeps it.

With WebP as the format, a clip in which nothing moves stays as it is: the WebP would be a still picture.

A clip that is damaged or cut off counts as failed and stays. In a full run the video stage then saves its intact part and keeps the original too.

AV1 encodes take a lot of memory, so only one runs per four cores, and fewer when memory is short. An AV1 encode of a GIF or a clip stops after 10 minutes. Frames narrower than 32 pixels are encoded with `libaom-av1`, because `libsvtav1` hangs on them.

## Animated WebPs from GIFs

`media-optimizer-webp` is a command of its own, for WebPs that already exist. It finds animated WebPs that came from GIFs and converts them to AVIF, which is smaller. On its own it changes nothing:

```bash
media-optimizer-webp ~/Pictures              # the report
media-optimizer-webp ~/Pictures -v           # every file, not only the first 30
media-optimizer-webp ~/Pictures --convert    # to AVIF; the WebPs go to the trash
```

- A WebP counts as made from a GIF when the journal says so, or when it has every mark that GIF conversion leaves: lossless frames, timing in hundredths of a second, at most 256 colours per frame, no partial transparency.
- One that only has a GIF's timing is a "maybe", because a 25 fps video looks the same. `--include-maybe` converts those too, `--only-journal` only the certain ones.
- The result needs every frame, the same runtime and a picture close to the WebP's, or the WebP stays.
- WebPs with transparency or metadata stay WebP, because the AVIF would lose them.
- `--keep-webp` keeps the WebPs, and `--crf` sets the quality.
- It also lists WebPs labelled animated that aren't: no frame, one frame, or every frame the same.
- It needs ffmpeg 9 or newer, which can read animated WebP.

## Videos

Videos become HEVC. Already efficient sources (HEVC, VP9, AV1) and files under 5 MB (`--min-size`) are left alone.

- **Graphics card or CPU**: with **Video encoder** *auto*, the graphics card takes videos above 3,500 kb/s (`--threshold`) and from 1080p on, and the CPU the rest. Two encodes run on the graphics card at the same time (`--gpu-workers`), and one on the CPU.
- **A test first**: a few short slices spread over the video are encoded first. A video that wouldn't shrink enough is left alone.
- **Container**: *auto* writes MP4 for MP4, MOV and M4V sources and MKV for the rest, because MP4 can't hold Opus sound or SRT subtitles. If a stream still can't be copied, one more try uses AAC sound and drops the subtitles.
- **Checks**: the runtime must match, and samples of the picture are compared with the original. A video whose picture looks wrong is kept, and so is its original. `--strict-visual` throws it away instead.
- **Several video tracks**: the result could hold only one of them, so such a video is reported as `[UNSUPPORTED]` and stays.
- **Damaged sources**: the intact part is saved, and the original is always kept.
- **A failing graphics card**: the file goes to the CPU, and so does everything still waiting.
- **In place**, the result is called `name_h265.mp4`. `rename_inplace` (`--rename-inplace`) gives it the original's name once the original is gone, if the extension stays the same.

### Checking videos later

```bash
media-optimizer verify ~/Videos /mnt/archive          # report only
media-optimizer verify ~/Videos /mnt/archive --fix --run
```

`verify` checks every video in the target folder against its original. It reports `[UNREADABLE]`, `[DURATION]` (the runtime differs) and `[PICTURE?]` (the picture comparison stays below 18 dB, `--psnr-min`). A low value is a suspicion, not proof.

- Without `--fix`, no video changes; the originals of broken results are listed in the target's `.broken_videos.txt`. With `-n`, nothing is written or deleted.
- `--fix` deletes the broken results, so the next run converts their originals again. `--run` starts that run at once.
- A result counts as an original's when the name and the modification time match. With the name alone (after copying the target without its times) it is checked, but `--fix` only names it.
- `--keep-samples DIR` keeps the compared stills, in the target's folder structure.

## A name that's taken

When `photo.jxl` exists already as `photo.png` is converted, the two are compared:

- If it's `photo.png`'s own result from an earlier run, or shows the same picture, `photo.png` stays as it is.
- If it's a different picture, the result becomes `photo_1.jxl`.

This holds for pictures, GIFs and clips. Of two videos with the same result name, only the first is converted.

## Metadata

- Results keep their original's modification time.
- JPEG XL from a JPEG keeps all metadata, readable by ordinary programs.
- PNG metadata is copied with exiftool, if it's installed. If copying fails, the original is kept. `img_copy_metadata` `always` refuses to start without exiftool.
- Videos keep their container's tags, but not cover art or MKV attachments.

## When the graphics card fails

### Encoding doesn't start

With `vaapi_device` *auto*, every render node is tried, and if all fail, ffmpeg's error is shown. Common causes:

- The wrong node. `ls -l /dev/dri/by-path/` lists them. With a graphics chip in the processor, `renderD128` is often that one.
- No permission: `id` must list the group `render`.
- A driver too old for the card. RDNA 4 needs Mesa 25.0 and Linux 6.13 or newer.
- Fedora's VA drivers without HEVC: `sudo dnf swap mesa-va-drivers mesa-va-drivers-freeworld` (RPM Fusion).

With `--encoder gpu` the run stops instead of using the CPU.

### The picture is broken

A graphics card can write unusable videos without any error: fragments at the top, the rest green. `gpu-selftest` tries variants of the settings on a real video and compares each result's picture:

```
media-optimizer gpu-selftest ~/Videos/clip.mp4

  Variant       Description                        Result     PSNR
  original      original command, device after -i  usable     47 dB
  hvc1          like original + -tag:v hvc1        BROKEN     5 dB
  av1           av1_vaapi instead of hevc_vaapi    usable     57 dB
```

The settings that helped elsewhere: `gpu_bf` 0 (no B-frames), `gpu_rc_mode` `VBR`, or another encoder in `gpu_codec` (`av1_vaapi` or `hevc_vulkan`). Leave `hevc_tag` empty: `hvc1` breaks the picture with some drivers.
