"""Which folders of the source a run covers (the same model as keepbest's).
The page's tree chooses them.

The choice ends up in two settings, so a resumed run keeps it and a config
can preset it:

    subfolders       "include" or "exclude"; "ask" asks on the page
    exclude_folders  folders whose own files are left out, relative to the
                     source in "/" form, "." for the files directly in it

Excluding a folder covers only its own files, so a folder can be left out
while its subfolders are still processed. Single files chosen in the tree
replace both (``chosen_paths``, files.Chosen).
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Callable

from . import files, ui
from .i18n import tr

ROOT = "."
IMAGE_EXTS = ("jpg", "jpeg", "png", "gif")


# --- counting --------------------------------------------------------------------
def media_counts(source: Path, settings, found: list | None = None) -> dict[str, tuple[int, int]]:
    """(images, videos) directly in each folder below source, over the whole
    tree regardless of the current choice, so the picker can show what an
    excluded folder holds. *found* gets (folder, path, is_video) of each file."""
    images = files.extension_matcher(IMAGE_EXTS)
    videos = files.extension_matcher(settings.video_extensions, exclude_parts=True)
    counts: dict[str, tuple[int, int]] = {}
    ui.progress("  " + tr("Looking for subfolders..."))
    try:
        for path in files.find_files(source, lambda name: images(name) or videos(name),
                                     include_hidden=settings.include_hidden, report=False):
            rel = files.relative_folder(path.parent, source)
            i, v = counts.get(rel, (0, 0))
            is_video = videos(path.name)
            counts[rel] = (i, v + 1) if is_video else (i + 1, v)
            if found is not None:
                found.append((rel, path, is_video))
    finally:
        ui.progress_done()
    return counts


class CacheView:
    """Which of the picker's files a run would skip because a stage's cache
    already has their outcome (done, discarded as larger, already HEVC, ...):
    the image, GIF and video stages' caches, read once and never written.
    An entry counts only while the file is unchanged and the settings it
    depends on are the same, so counts() takes the settings to check with.
    Not the clip stage's cache: what it remembers (not selected, discarded)
    still goes to the video stage."""

    def __init__(self, source: Path, work_dir: Path, found: list, include_hidden: bool) -> None:
        from . import cache
        from .stages import gifs, images, video

        self.found = found
        self._stages = []
        for name, keys, optional in ((".img_cache.txt", images.ImageStage.cache_settings, ()),
                                     (".gif_cache.txt", gifs.GifStage.cache_settings, ()),
                                     (cache.VIDEO_CACHE, video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL)):
            path = work_dir / name
            if name == cache.VIDEO_CACHE and not path.exists() and (source / name).is_file():
                path = source / name          # the video stage copies it over at its start
            stage = cache.StageCache(path, enabled=True, dry_run=True, fingerprint="", read_only=True)
            stage.load()
            stage.merge_subfolders(work_dir, source, include_hidden)
            stage.relocate(source, lambda: [path for _, path, _ in found])
            self._stages.append((name, keys, optional, stage))

    def _stage_for(self, path: Path, is_video: bool):
        name = ".gif_cache.txt" if path.suffix.lower() == ".gif" else ".img_cache.txt"
        if is_video:
            from .cache import VIDEO_CACHE
            name = VIDEO_CACHE
        return next(stage for stage in self._stages if stage[0] == name)

    def known(self, settings) -> Callable[[Path, bool], bool]:
        """Tells of (path, is_video) whether the stages would skip it with *settings*."""
        from . import cache

        prints = {name: cache.fingerprints(settings, keys, optional) for name, keys, optional, _ in self._stages}

        def skipped(path: Path, is_video: bool) -> bool:
            name, _, _, stage = self._stage_for(path, is_video)
            return stage.lookup(path, prints[name]) is not None
        return skipped

    def counts(self, settings) -> dict[str, tuple[int, int]]:
        """(images, videos) per folder that the stages would skip with *settings*."""
        known = self.known(settings)
        skipped: dict[str, tuple[int, int]] = {}
        for rel, path, is_video in self.found:
            if not known(path, is_video):
                continue
            i, v = skipped.get(rel, (0, 0))
            skipped[rel] = (i, v + 1) if is_video else (i + 1, v)
        return skipped


def folder_files(found: list, rel: str) -> list[tuple[Path, bool]]:
    """(path, is_video) of the files directly in a folder, by name."""
    return sorted(((path, is_video) for r, path, is_video in found if r == rel), key=lambda f: f[0].name.lower())


def chosen_paths(source: Path, settings, picked: dict[str, dict]) -> list[str]:
    """The files the page's tree selects, relative to source. picked: the
    folders with only some of their files, {"only": names} or {"without":
    names}; exclude_folders are the ones without any, the rest counts whole."""
    found: list = []
    media_counts(source, settings, found)
    parts = {rel: (kind == "only", set(names)) for rel, part in picked.items() for kind, names in part.items()}
    excluded = {files.normalize_folder(f) for f in settings.exclude_folders}
    out = []
    for rel, path, _ in found:
        if rel in parts:
            only, names = parts[rel]
            wanted = (path.name in names) == only
        else:
            wanted = rel not in excluded and (settings.subfolders != "exclude" or rel == ROOT)
        if wanted:
            out.append(os.path.relpath(path, source))
    return out


def subfolder_entries(counts: dict[str, tuple[int, int]]) -> list[str]:
    """Subfolders with images or videos, plus the folders between them and
    the source so the tree has no gaps, in tree order."""
    rels: set[str] = set()
    for rel in counts:
        parts = PurePosixPath(rel).parts
        for depth in range(1, len(parts) + 1):
            rels.add("/".join(parts[:depth]))
    rels.discard(ROOT)
    return sorted(rels, key=lambda r: PurePosixPath(r).parts)


def resolve(settings) -> None:
    """Settle subfolders="ask" before a run: the page asks with its tree, any
    other run takes the subfolders along."""
    if settings.subfolders == "ask":
        settings.subfolders = "include"
