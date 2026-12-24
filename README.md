# Pi Pilot

**Docker and server management for your Linux servers, in the browser.** Run, deploy, update and watch the
containers on every server from one page, with no Portainer and no agent: compose files checked against the server
before anything starts, one-click community app templates, automatic image updates with roll-back, and live
per-container graphs. Alongside them: live processes and performance, services, updates, firewall, scheduled tasks,
logs and a terminal, for a Raspberry Pi, home servers and cloud VMs, all in tabs on one page. **Agentless:** Pi Pilot
talks plain SSH, so nothing is installed on the servers it manages.

[![Watch the 78-second tour of Pi Pilot: containers, checked deploys, automatic updates, clean-up, the server tools and security](docs/tour.jpg)](https://technochat.in/pi-pilot/#watch)

**[Watch the 78-second tour](https://technochat.in/pi-pilot/#watch)** on the website (it starts muted).

![Pi Pilot, dark theme: the Containers screen, with live stats, image update badges and the selected container's logs](docs/screenshot-containers.png)

![Pi Pilot, dark theme: the Performance screen of a Raspberry Pi, with CPU, memory, disk, network and temperature graphs](docs/screenshot-dark.png)

![Pi Pilot, light theme: the Performance screen in the light theme](docs/screenshot-light.png)

[![MIT licence](https://img.shields.io/badge/licence-MIT-e11d63)](LICENSE) ![Version 1.0.28](https://img.shields.io/badge/version-1.0.28-0ea5e9)

**Contents** — [Highlights](#highlights) · [Requirements](#requirements) · [Install](#install) ·
[First run](#first-run) · [Adding servers](#adding-servers) · [Screens](#screens) · [Security](#security) ·
[Data](#data) · [Versions](#versions) · [Project layout](#project-layout) · [Credits](#credits) · [Licence](#licence)

---

## Highlights

### Docker and containers

No Portainer, agent or extra container is needed on the servers.

#### Every container, every server

- Start, stop, restart, pause, recreate and remove, one container or many at once.
- Live CPU, memory and restarts, with image update badges.
- Logs with a filter, and a shell inside any container.
- Coloured tags for each deployment. Start, stop or delete a whole deployment at once.
- A **Performance** tab for each container: CPU, memory, disk and network, plus cloudflared's tunnel by Cloudflare
  data centre and WireGuard by peer, with a full-screen view.
- Host-network containers show the ports they really listen on.
- **Clean Up** finds unused images, networks and volumes. Volumes go only when you tick them and type DELETE.

#### Deploy with Compose

- Paste or upload a compose file, name the deployment and press **Check**. Docker's own validator runs on the server,
  plus checks for:
  - ports in use, including ones only the host can see (host-network containers, WireGuard's kernel socket, and the
    ports a host-network service will open)
  - container names
  - networks: driver, bridge name, overlapping subnets, clashes with the server's own network
  - fixed IP addresses: inside the subnet, not the gateway, not taken
  - volumes, folders the container can't write to, and mounts that miss the image's own data folder
    (`/backup` vs `/backups`)
  - unset variables, `$` signs in hashes and image tags
  - images with no build for the server's processor, and free disk space for the downloads
- Each problem shows its line, a plain explanation and, where possible, a one-click fix.
- Missing folders are created at deploy, owned by the user the container runs as (`user:`, PUID/PGID, or the user
  the image sets).
- Deploy pulls images with progress, starts everything and waits until it keeps running (and passes its health check,
  where it has one).
- Everything it makes is tagged with the deployment's name. Stacks made by Compose or Portainer open from the
  container's menu (Portainer ones view-only).
- Rename a deployment by redeploying it under a new name: volumes are kept, and the old one comes back if the new one
  fails.

#### Deploy from a template

- **Deploy → From Template** opens the self-hosting community's Portainer app lists, picked for the server: ARM lists
  such as pi-hosted on a Raspberry Pi, x86 lists such as Portainer's and Lissy93's elsewhere, LinuxServer.io on both.
- While any server has Docker, the lists and all their icons are kept on disk in the background (checked every 6
  hours, downloaded again only when a list changed). The gallery opens at once and shows when each list last changed.
- Pick an app and fill in its settings. A time zone is a searchable list of the server's zones.
- The app opens as an ordinary compose file in the Compose window, with a short suggested name, ready to check and
  deploy.
- Data goes in `/data/<name>/`. Folders a template keeps elsewhere (Portainer's, `/srv/lsio`, `/mnt/…`) move there,
  and the server's own files (the Docker socket, `/etc/localtime`) stay.
- A **Template Notice** lists what Pi Pilot changed, and every path can still be edited before deploying.
- Add lists or paste your own templates in App Settings → Containers.

#### Automatic container updates

- Per container, or one setting for all. Check the registry hourly, every 6 hours, daily or weekly.
- **Download only:** only the newest image is kept, and earlier downloads nothing uses are deleted.
- **Download and redeploy:** Compose containers with `docker compose up -d`, others recreated with exactly the same
  ports, volumes, networks and settings.
- If the new container doesn't keep running or fails its health check, the old one is put back. The old image is
  removed only after a successful update.
- A failed check is retried after 15, 30 and 60 minutes, and a failed update once after an hour. Email goes out only
  for the final result.
- Every run is kept in a history for 90 days. One report per run (even when Pi Pilot updates itself) can go out by
  email or Telegram.
- Public registries only.

### Servers and system

- **Many servers, one window.** Each server opens as a tab, like a browser. The Pi Pilot menu lists them all with a
  status dot, a live reading and a notification bubble.
- **Near-live, like Windows Task Manager.** The open tab updates every second (or 2 s, 5 s, or paused). Every other
  server keeps a light watch in the background: a reading every few seconds, health checks and notifications.
- **Agentless.** One SSH connection per server. Live readings use the server's own `python3` when it has one; nothing
  is copied there or left running.
- **Adapts to each server.** Screens and readings that don't apply are left out: no Wi-Fi card on a wired VM, no
  temperature on a VM without a sensor, no Docker screen without Docker, Raspberry Pi tools only on a Pi.
- **Built-in terminal.** Real terminal tabs (xterm.js) to the server or into a container, with a shell picker for
  containers, copy and paste, a pop-out window and an extra key row on phones.
- **Admin and read-only users, two-step sign-in.** Authenticator-app codes (TOTP) with recovery codes are required
  for admins; Read Only users may skip them. Every change asks for a fresh code first (one from the last 5 minutes);
  under App Settings → Users → **Code (OTP) Required For** an admin can turn the code off per task, such as
  Containers, Services or Time Zone & Clock. All are on by default, and saving that choice always asks for a code.
- **Email and Telegram alerts, never a flood.** Per alert and per server: automatic container updates, security
  updates the server installed by itself, a weekly update report, and problems from the health check (sent once
  after 10 minutes, and again when fixed, at most one message every 30 minutes per server). Telegram messages use
  its own formatting (**Send Sample** shows every style), and **View Log** lists every email and Telegram message
  sent or tried, with the reason when one failed, for 90 days.
- **fwknop port knocking.** For servers whose SSH port stays closed until a signed fwknop packet opens it. Read the
  keys from the fwknop client's QR code.
- **Built-in help.** The **?** beside your initial (or F1) opens Help at the screen you are on: every screen explained,
  with screenshots, steps and tips, and a search.
- **Each server's own clock.** Every server page shows that server's time and zone. Auto-Update, backups and the
  weekly report go by each server's own clock (or Pi Pilot's, if you prefer), and every schedule names its zone.
- **Phone and tablet friendly.** Dark (default) and light themes, flat and square.

## Requirements

- **Where Pi Pilot runs:** Docker (a Raspberry Pi, a NAS, any Linux box; `linux/amd64` and `linux/arm64` images), or
  Windows with Python 3.11 or newer.
- **Each managed server:** Linux with an SSH server (tested on Raspberry Pi OS, Debian and Ubuntu; other distributions
  should work for most screens). For live readings: `python3` (most distributions have it).
  For admin actions (services, updates, firewall, power): `sudo` without a password, or signing in as root. Without
  them Pi Pilot still shows what it can.

## Install

### Docker / Portainer

Use [`docker/docker-compose.yml`](docker/docker-compose.yml): paste it into Portainer (Stacks › Add stack › Web
editor) or run it with Docker Compose:

```sh
docker compose -f docker/docker-compose.yml up -d
```

The image is `ghcr.io/saugatadatta/pi-pilot:latest`, built by GitHub Actions on every push to `main`. The page is on
port **8770**: `http://<docker-host>:8770`. To stay on a release, use a version tag instead of `latest`, such as
`ghcr.io/saugatadatta/pi-pilot:1.0.28` (see [Versions](#versions)).

### Windows, one click

Download the repository and right-click **`run.ps1` › Run with PowerShell**, or in PowerShell:

```powershell
.\run.ps1
```

The first run makes a private Python environment (`.venv`) next to the script and installs the three packages Pi Pilot
needs, then opens the page. Options: `-Port 8770`, `-Lan` (let phones and other PCs on your network open it; default
is this PC only), `-NoBrowser`, `-DataDir <folder>` (default `%LOCALAPPDATA%\PiPilot`).

## First run

1. Open the page. It asks for a **setup code**, which is in Pi Pilot's log: `docker logs pi-pilot`, or the window
   `run.ps1` opened.
2. Create the first admin user and password.
3. Scan the QR code with an authenticator app (Microsoft Authenticator, Google Authenticator, 2FAS, …), type its
   code, and save the 10 recovery codes.

![The sign-in page](docs/signin-light.png)

## Adding servers

**Pi Pilot menu › Add Server…** (admins). Give the address, port and user, then choose how to sign in:

| Sign in with | What happens |
|---|---|
| **Password** | Used once: Pi Pilot signs in, adds its own key to the user's `authorized_keys`, and forgets the password. |
| **Private key** | Paste or upload your own key; keys with a passphrase work too. Stored on Pi Pilot's data volume, readable only by Pi Pilot. |

**Test Connection** runs every check in order (fwknop packet, reaching the port, the server's identity, signing in,
detecting what's installed) and shows progress in one bar. The server's SSH identity is saved on first contact and
checked every time after. **Edit Connection…** in a server's menu changes any of it later.

**fwknop.** Switch it on to send a signed packet (Single Packet Authorization) before each connection: fwknopd on the
server then opens SSH for Pi Pilot's address for a short time. Enter the key and HMAC key, or read them from the fwknop
client's QR image. Pi Pilot never changes a server's firewall to open SSH itself.

To set fwknop up on a Debian or Ubuntu server, use
[`fwknop-server-setup.sh`](app/static/help/fwknop-server-setup.sh) (also under **Help → Adding A Server**). It installs
fwknopd, makes the keys, closes the SSH port to everyone who hasn't knocked (knock only, or with one trusted address)
and shows the client settings as text or a QR code. A wrong setting undoes itself after 5 minutes.

```sh
curl -fsSLO https://raw.githubusercontent.com/saugatadatta/pi-pilot/main/app/static/help/fwknop-server-setup.sh
sudo bash fwknop-server-setup.sh            # set up (or show the current setup)
sudo bash fwknop-server-setup.sh --show-text   # client settings as text   (--show-qr: as a QR code)
sudo bash fwknop-server-setup.sh --clear-ip    # knock only: remove the trusted address
```

## Screens

| Group | Screens |
|---|---|
| Monitor | Processes (sortable, grouped, end/priority, details panel), Performance (CPU time split, caches and flaws; memory detail; disk IOPS and file system; network packets, link and Docker networks; temperature) |
| Containers | Containers with start, stop, restart, pause, logs, live stats, a Performance tab per container (CPU, memory, disk, network; cloudflared's tunnel by Cloudflare DC and WireGuard by peer for host-network containers) with a full-screen view, ports host-network containers listen on, image update badges, automatic updates, image pull with progress, shell, Compose stacks (view, edit, deploy, or start from a community template) with coloured stack tags, whole-deployment start/stop/restart/delete, Deploy History (log and compose file of each run), and Clean Up of unused images, networks and volumes (volumes only when ticked one by one and confirmed by typing DELETE) |
| Network | Network And Routing (interfaces, routes, Docker networks map, speed test), Firewall |
| Manage | Health Check, Updates And Software, Services, Startup, Scheduled Tasks (cron and timers, in plain words), Storage (drives, usage, drive speed test), Backup And Restore, Users And Logins, Logs |
| System | Hardware, Overclock (Raspberry Pi only, with a trial boot that rolls back), System And Power |

Notifications (the bell) collect warnings such as under-voltage, high temperature, a container that keeps restarting,
or a failed service. Everything that changes a server asks for confirmation first.

**Load times** (App Settings → Servers → Show Load Times, off by default): a badge beside each screen's title shows
how long it took to load and, on hover, how much of that was SSH, waiting for a free SSH place or connecting. Every
load is kept in a log (View Log) to compare servers and days. Responses also carry a standard `Server-Timing` header
while it is on.

## Security

- Admins sign in with a password **and** an authenticator code; an account made admin without one is signed out until
  it sets one up. Read Only users may skip the code. Repeated wrong tries lock the address for a while.
- **Read Only** users see only the servers an admin chooses for them (Users → ⋯ → Choose Servers…). They can't
  change anything, open a terminal, see App Settings, server accounts and sign-ins, or backups, and never get a
  server's address, port, sign-in user or fwknop settings: IP and MAC addresses are blanked in everything they're
  sent, live streams included. The server enforces all of this, not just the page.
- No server passwords are stored. The SMTP password and the Telegram bot token are the exceptions: they are kept
  encrypted with a key in the data folder and never sent back to the page.
- Pi Pilot never redeploys its own container unless you turn that on (it asks you to confirm, since nothing is left
  to roll it back); by default it only downloads its own new image. Secrets in command lines (tokens, passwords) are masked before they reach the page;
  Read Only users see container environment variable names only.
- Pi Pilot protects the SSH service and its own container from being stopped from its own pages.
- Helper scripts get their input on standard input, never on the command line, so secrets don't show in `ps`. Files
  that may hold secrets (Pi Pilot's data, saved compose files and `.env`) are created readable by their owner only.
- Behind https (for example a Cloudflare Tunnel), the sign-in cookie is marked `Secure`, so the browser never sends it
  over plain http.
- Wrong sign-ins are counted per visitor address. Behind Cloudflare's tunnel or a proxy on the same machine, every
  visitor arrives from `127.0.0.1`, so Pi Pilot takes the visitor's address from the proxy (`CF-Connecting-IP`, else the
  last `X-Forwarded-For`) and someone guessing passwords can't lock you out too. It trusts these only from the same
  machine; a proxy elsewhere is added with `PIPILOT_TRUSTED_PROXIES=10.0.0.5` (comma separated).
- If you only open Pi Pilot through a tunnel that runs on the same machine (host network), set
  `PIPILOT_BIND=127.0.0.1` so the sign-in page isn't reachable from the rest of your network at all.
- Keep the page on your home network, or behind a tunnel with its own sign-in. Run it as `-Lan` only on networks you
  trust.

## Data

Everything is in one folder (the `pi-pilot-data` volume, or `%LOCALAPPDATA%\PiPilot` on Windows): Pi Pilot's own SSH
key, users and sessions, the server list, each server's saved identity, keys and settings, and a few days of history.
Back it up; deleting it starts Pi Pilot fresh.

## Versions

Pi Pilot uses [semantic versions](https://semver.org). **About Pi Pilot** (in the Pi Pilot menu, and in App Settings)
shows the version and the build it runs. Every push to `main` publishes `latest`; each release tag `vX.Y.Z` also
publishes `X.Y.Z` and `X.Y`, so you can stay on a release you know works.

## Project layout

```
app/                 the app: Python backend (asyncio + asyncssh) and the page (static/)
  server.py          entry point
  servers.py         server list, add / edit / test, fwknop (spa.py)
  host.py, live.py   the SSH link and live readings per server
  api_*.py           one file per area: processes, containers, units, network, maintenance …
  autoupd.py         automatic container updates: settings, schedule, history (au_remote.py runs on the server)
  mailer.py          email settings and the update report
  notifier.py        Telegram, and which alerts go where
  msglog.py          the log of every email and Telegram message
  templates.py       community template lists for Deploy → From Template
  alerts.py          security-update, weekly-report and problem alerts
  auth.py            users, sessions, two-step sign-in
  static/            shell (tabs), app screens, sign-in page, vendor libraries (xterm.js, jsQR)
    help/            the built-in Help: topics (help.js), window (help-ui.js) and screenshots (img/)
  version.py         version number and About details
docker/              Dockerfile and docker-compose.yml
.github/workflows/   builds and publishes the image
run.ps1              one-click run on Windows
requirements.txt     asyncssh, bcrypt, segno
```

## Credits

**+Deploy → From Template** reads app lists that the self-hosting community makes and keeps up to date.
Pi Pilot downloads them from their own repositories (and keeps a copy for the gallery) and doesn't ship them. All credit for the apps and templates goes to:

- [pi-hosted](https://github.com/novaspirit/pi-hosted) by novaspirit: apps for the Raspberry Pi
- [LinuxServer.io templates](https://github.com/technorabilia/portainer-templates) by Technorabilia, made from
  [LinuxServer.io](https://www.linuxserver.io/)'s data
- [Portainer templates](https://github.com/portainer/templates), Portainer's own list
- [portainer-templates](https://github.com/Lissy93/portainer-templates) by Lissy93, gathered from many sources

Pi Pilot is built with [asyncssh](https://github.com/ronf/asyncssh), [bcrypt](https://github.com/pyca/bcrypt),
[segno](https://github.com/heuer/segno), [xterm.js](https://github.com/xtermjs/xterm.js) and
[jsQR](https://github.com/cozmo/jsQR).

## Licence

[MIT](LICENSE): free to use, change and share, with no warranty.
