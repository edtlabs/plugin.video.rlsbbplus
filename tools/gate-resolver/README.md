# protected.to gate resolver

RLSBB+ gate links (`protected.to/f-...`) sit behind a Cloudflare check and an
image captcha. The Kodi box cannot pass the check itself: plain `requests` gets
403, and cloudscraper, cfscrape and curl_cffi fail on its Python stack. A real
Chrome can pass it. This service uses Chrome, reads the captcha, follows the
nested gate pages, and returns the hoster link as JSON.

**Run it on your own computer, with your own Chrome, and reach it over your own
Tailscale or LAN.** That is the verified setup. Each user runs their own copy;
nothing here needs the author's laptop, Chrome profile or tailnet. The add-on
asks for the service only when the `gate_resolver` setting is set. Without it,
gate links fail the plain fetch and every other source works as before.

## Quick start (Linux)

You need `google-chrome` (or Chromium), `xvfb`, `python3` and about 400 MB for
the venv and Chrome profile. Tailscale is optional but recommended. Run these
commands from the repository root.

    cd tools/gate-resolver
    ./setup.sh
    ./run.sh

`run.sh` prints the address to use, for example:

    listening on http://100.64.0.10:8790 (tailnet)

It binds to this host's Tailscale IPv4 address when there is one, else to its
LAN address. It binds one address, not both. Choose an address yourself with
`--bind`:

    ./run.sh --bind 192.168.1.50 --port 8790

Then set the same address in Kodi: **Add-ons → RLSBB+ → Settings → General →
Gate resolver URL**, for example `http://100.64.0.10:8790` or
`http://192.168.1.50:8790`. The box must be on the same tailnet or LAN. With
Tailscale MagicDNS on, the machine name also works: `http://my-host:8790`.

The service has no login. Keep it on your LAN or tailnet; never publish port
8790 on the internet.

## Keep it running

`run.sh` stays in the foreground. To start it at login, use a systemd user
service (replace the working directory with your clone path):

    mkdir -p ~/.config/systemd/user
    cat > ~/.config/systemd/user/rlsbb-gate-resolver.service <<'EOF'
    [Unit]
    Description=RLSBB+ protected.to gate resolver

    [Service]
    WorkingDirectory=%h/plugin.video.rlsbbplus/tools/gate-resolver
    ExecStart=%h/plugin.video.rlsbbplus/tools/gate-resolver/run.sh
    Restart=on-failure
    RestartSec=10

    [Install]
    WantedBy=default.target
    EOF
    systemctl --user daemon-reload
    systemctl --user enable --now rlsbb-gate-resolver

`journalctl --user -u rlsbb-gate-resolver -f` shows its log. On a headless
host, `sudo loginctl enable-linger $USER` lets the user service start at boot.

## Verified

With the author's Chrome and Tailscale, a gate resolved through three gates
from the Kodi box in 5.7 s. A second call inside 5 minutes returned the cached
answer in 0.12 s. Auto-detection binds the same address. Other users' machines
and other gate folders are not verified.

## How it works

1. A dedicated Chrome profile passes the Cloudflare check. Its cookies and
   user agent are copied into a `requests` session. Chrome is not needed again
   until those cookies stop working; a background check refreshes them every
   20 minutes.
2. The gate page is fetched with that session. Only the first gate's code is
   fixed for the folder; it is saved in `codes.json`, so later calls are
   instant. Later gates make a new code on every page and are not saved. Each
   image is read by ddddocr, with the coloured digits cut out of the grid and
   normalised to one height, at several thresholds. A later gate gets up to 10
   fresh images.
3. The solved page names the next gate or the hoster link. The service follows
   up to three gates and returns only playable hoster links.
4. Results are cached for 5 minutes.

## Docker (experimental: the gate is not passing yet)

Needs Docker and about 2 GB of free disk for the image and data.

    cd tools/gate-resolver
    docker compose up -d --build

The image builds and `/health` works, but the container's Chrome did not pass
the gate in a clean test: the first browser pass succeeded, all three refresh
attempts failed with `Cloudflare challenge did not pass in 90s`, and `/resolve`
returned an error after 290 s. Do not rely on the Docker image for gate
playback. The direct host Chrome path above is the verified one.

The container binds 0.0.0.0 and publishes port 8790 on the host. Keep that port
off the internet.

## Files

- `session.json` - browser cookies and user agent, mode 0600.
- `codes.json` - solved codes by gate URL, mode 0600.
- `chrome-profile/` - the dedicated Chrome profile.
- `debug/` - captcha images from the last runs, for diagnosis
  (`GATE_DEBUG_DIR` changes the folder).

These are private: the cookies can pass the gate and the codes open folders.
They are gitignored. Never commit them.

## Limits

- The resolver host must be awake and the service must be running. If it is
  off or asleep, the box falls back and the gate fails as before.
- The first Chrome run after a long pause can take 1-3 minutes if Cloudflare
  challenges a fresh profile. Measured 2026-12-13 with a cleared profile:
  Chrome passed a new `Just a moment...` check in 5.9 s, and the first gate
  took 108 s. The add-on waits 20 s, so that first attempt
  can fall back to the plain path and retry once; the resolver keeps working
  and caches the answer, so the retry is fast. The periodic refresh makes the
  cold path rare. A gate request that lands while the refresh holds the lock
  can still hit the 20 s timeout and use its one retry.
- The service has no login. Keep it on a LAN or VPN; do not expose it to the
  internet.
- It requests only protected.to pages and the captcha image, plus the captcha
  POST the site expects. Chrome, like a normal browser, also loads the gate
  page's own third-party ad/tracker scripts; the service does not click ads or
  use them.
- Linux is verified. Windows and macOS are untested.
- It is a helper, not an on-box solver: the box cannot pass the check itself.
  A public hosted resolver with a real Chrome would remove the per-user host,
  but none is hosted here; that needs a server and an account, and is a
  separate decision.

## Troubleshooting

- `docker compose logs -f` shows the Docker service log.
- `no DISPLAY` - on a direct run, start it with `./run.sh`, not the raw Python
  file.
- `Cloudflare challenge did not pass` - wait a minute and retry; Cloudflare
  sometimes refuses a fresh profile. The profile is reused after a pass.
- `captcha was not solved after 10 tries` - retry; look at the latest images
  in `debug/`. The codes are five digits.
- `Address already in use` - another copy is running; stop it or use `--port`.
- `cannot listen on 100.x.y.z` - Tailscale is down or the address changed;
  start with `--bind <this host's LAN address>` instead.
- A stale `session.json` is harmless: a 403 makes the service refresh it. To
  force a fresh browser, delete it and restart.
- The service log prints digit counts, not the codes.
