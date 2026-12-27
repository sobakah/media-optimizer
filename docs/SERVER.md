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

Without `--listen`, none of this changes anything.

## With keepbest

keepbest in server mode starts media-optimizer in server mode too, on a port of its own. How to set that up is in keepbest's [docs/SERVER.md](https://github.com/sobakah/keepbest/blob/main/docs/SERVER.md#media-optimizer).

## What's different on the page

- Every device sees the same form and the same run.
- A run goes on when the page is closed, whoever closes it. There is no **Close**, except **Back to …** on a page keepbest opened.
- There is no update check and no desktop notification.

**Trash**: a NAS's own recycle bin doesn't show what a container moved to the trash. **Trash** on the page lists what media-optimizer and keepbest moved there from inside `--root`.

- **Restore** puts a file back where it was, but never over a file that is there again.
- **Delete for good** can't be undone.
- Neither works while a run goes on.

## In a container

- Stop it with SIGINT (`STOPSIGNAL SIGINT`). A run in progress saves its state first.
- Update media-optimizer with a new image.
- Keep the config folder (`~/.config/media-optimizer`) and the state folder (`~/.local/state/media-optimizer`) on a volume.
