# Server mode

With `--listen`, media-optimizer answers the other devices at home instead of only your own computer, for example from a container on the NAS that holds your pictures.

```bash
MEDIA_OPTIMIZER_PROXY_KEY_FILE=/run/secrets/proxy_key \
  media-optimizer run --listen 0.0.0.0:8081 --root /photos --allow-host nas.local:8445
```

**Don't forward the port from your router.** Server mode is made for your home network.

## The login

media-optimizer starts only with exactly one of these two:

- **A reverse proxy logs in** (Caddy with `basic_auth`, say). The proxy adds a secret key to every request, in the header `X-Proxy-Key`. Set `MEDIA_OPTIMIZER_PROXY_KEY_FILE` to a file that holds the key. Requests without it are refused, so nobody gets in around the proxy.
- **media-optimizer asks for a password.** Set `MEDIA_OPTIMIZER_PASSWORD_FILE` to a file that holds it. After five wrong tries in a minute, an address has to wait.

## Options

| Option | Meaning |
|---|---|
| `--listen ADDRESS:PORT` | Where media-optimizer answers |
| `--root FOLDER` | The only folder the page may use, for the source and the target. The log and the file journal can only be set to a place inside it, and x265 parameters that read or write files are refused. The folder picker starts there and doesn't go above it |
| `--allow-host NAME[:PORT]` | A name your browsers use for the server (the proxy's). Can be given more than once |
| `--behind-https` | With the password: a proxy in front speaks HTTPS |
| `--allow-return URL` | A page outside this computer that `--return-url` may lead to, such as keepbest's on the same NAS |
| `--trash-days DAYS` | Cleans up the trash: what has been in it for more than this many days is deleted for good. Without it, media-optimizer never empties the trash |
| `--recycle-bin` | Moves originals to the NAS's own recycle bin instead of a trash folder ([how](#the-nass-recycle-bin)) |

Without `--listen`, none of this changes anything.

## With keepbest

keepbest in server mode starts media-optimizer in server mode too, on a port of its own. How to set that up is in keepbest's [docs/SERVER.md](https://github.com/sobakah/keepbest/blob/main/docs/SERVER.md#media-optimizer).

## What's different on the page

- Every device sees the same form and the same run.
- A run goes on when the page is closed, whoever closes it. There is no **Close**, except **Back to …** on a page keepbest opened.
- There is no update check and no desktop notification.
- **Notification** is chosen on each device and needs HTTPS. Browsers on phones may not offer it.
- The page speaks the language of the browser that opens it, English or German, unless the setting `language` names one.

**Trash**: without `--recycle-bin`, a NAS's own recycle bin doesn't show what a container moved to the trash. **Trash** on the page lists what media-optimizer and keepbest moved there from inside `--root`.

- **Restore** puts a file back where it was, but never over a file that is there again.
- **Delete for good** can't be undone.
- Neither works while a run goes on.

**Automatic clean-up** is off unless you start media-optimizer with `--trash-days`, for example `--trash-days 30`. The Trash view and the lines media-optimizer prints at its start say whether it is on.

- It runs when media-optimizer starts and then once a day, also during a run.
- It deletes what **Trash** lists, whichever of the two programs moved it there. A file without a readable date stays.
- If keepbest's server uses the same folders, give both the same number of days: the smaller one counts.

## The NAS's recycle bin

A UGREEN NAS has a folder `#recycle` at the top of a share. With `--recycle-bin`, media-optimizer moves originals there as the NAS does: under their path in the share, with the time of the deletion.

- media-optimizer looks for `#recycle` in the folders above each file. If a container has only single folders of a share, mount `#recycle` beside them, as it lies in the share:

  ```yaml
  - /volume1/share/Photos:/share/Photos
  - /volume1/share/#recycle:/share/#recycle
  ```

- media-optimizer says at its start which recycle bins it found. Files without one above them go to the trash folder as usual.
- **Trash** lists the originals media-optimizer and keepbest moved there, and **Restore** works for them too. It doesn't list what was deleted in other ways.
- The NAS empties its recycle bin itself. `--trash-days` doesn't touch it.

## In a container

The repository has a `Dockerfile`. Build the image with podman or docker (`docker build` takes the same options):

```bash
git clone https://github.com/sobakah/media-optimizer.git
cd media-optimizer
podman build -t media-optimizer .
```

The image is for x86-64. It brings its own ffmpeg and the driver for AMD graphics.

Then start it, here with a `compose.yaml` and media-optimizer's own password:

```yaml
services:
  media-optimizer:
    image: media-optimizer
    user: "1000:1000"                 # who the pictures belong to
    command: ["run", "--listen", "0.0.0.0:8081", "--root", "/photos", "--allow-host", "nas.local:8081"]
    environment:
      MEDIA_OPTIMIZER_PASSWORD_FILE: /run/secrets/password
    secrets: [password]
    volumes:
      - /path/to/photos:/photos
      - config:/config                # settings, state and the file journal
    ports: ["8081:8081"]
    init: true
    stop_grace_period: 5m
    restart: unless-stopped

volumes:
  config:

secrets:
  password:
    file: ./password                  # readable for the user above
```

- With podman as a normal user, add `userns_mode: keep-id` to the service, so that it is you in the container too.
- `podman stop` and `docker stop` let a run save its state first. In an image of your own, set `STOPSIGNAL SIGINT`.
- To convert videos on the graphics card, add `devices: ["/dev/dri:/dev/dri"]`, and `group_add` with the number of the group that owns `/dev/dri/renderD128` (`stat -c %g /dev/dri/renderD128`).
- Update media-optimizer with a new image: `git pull`, then build it again.
- Keep `/config` on a volume, as above. In an image of your own these are `~/.config/media-optimizer` and `~/.local/state/media-optimizer`.
