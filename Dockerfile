# media-optimizer's server mode in a container: docs/SERVER.md, "In a container".
FROM docker.io/library/python:3.13-slim-trixie AS ffmpeg

# Debian 13 has ffmpeg 7.1, which can't read animated WebP. This is BtbN's static GPL build; the
# last one of a month stays available for two years (this one until October 2028). For a newer
# one, take the address and the line in checksums.sha256 from github.com/BtbN/FFmpeg-Builds.
ADD --checksum=sha256:73e29a56974ae5a651133a04584c7483b21afe941e17dc91d79814a758b608d3 \
    https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-10-31-12-59/ffmpeg-n9.0.2-39-g7adfbe40dc-linux64-gpl-9.0.tar.xz \
    /tmp/ffmpeg.tar.xz
RUN python -m tarfile -e /tmp/ffmpeg.tar.xz /tmp && mv /tmp/ffmpeg-*/ /ffmpeg

FROM docker.io/library/python:3.13-slim-trixie

# mesa-va-drivers and libva-drm2 (loaded by BtbN's ffmpeg): HEVC on AMD graphics.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        libjxl-tools webp libimage-exiftool-perl \
        mesa-va-drivers libva-drm2 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ffmpeg /ffmpeg/bin/ffmpeg /ffmpeg/bin/ffprobe /usr/local/bin/
COPY --from=ffmpeg /ffmpeg/LICENSE.txt /usr/local/share/doc/ffmpeg/
ENV LIBVA_DRIVERS_PATH=/usr/lib/x86_64-linux-gnu/dri

COPY . /tmp/media-optimizer
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        /tmp/media-optimizer \
 && rm -rf /tmp/media-optimizer

# Settings, state and caches: one volume, for whatever user the container runs as.
RUN mkdir -p /config && chmod 0777 /config
ENV HOME=/config \
    XDG_CONFIG_HOME=/config \
    XDG_STATE_HOME=/config/state \
    XDG_CACHE_HOME=/config/cache \
    NO_COLOR=1
VOLUME /config

# Python as a container's first process ignores SIGTERM.
STOPSIGNAL SIGINT
EXPOSE 8081
ENTRYPOINT ["media-optimizer"]
CMD ["--help"]
