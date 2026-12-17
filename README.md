# Pi Pilot

**A Task Manager for your Linux servers, in the browser.** Live processes and performance, containers, services,
updates, firewall, scheduled tasks, logs and a terminal, for a Raspberry Pi, home servers and cloud VMs, all in tabs on
one page. **Agentless:** Pi Pilot talks plain SSH, so nothing is installed on the servers it manages.

![Pi Pilot, light theme: the Performance screen of a Raspberry Pi, with CPU, memory, disk, Wi-Fi and temperature graphs](docs/screenshot-light.png)

![Pi Pilot, dark theme: the same screen in the dark theme](docs/screenshot-dark.png)

**Contents** — [Highlights](#highlights) · [Requirements](#requirements) · [Install](#install) ·
[First run](#first-run) · [Adding servers](#adding-servers) · [Screens](#screens) · [Security](#security) ·
[Data](#data) · [Project layout](#project-layout)

---

## Highlights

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
  for admins; Read Only users may skip them. Risky changes ask for a fresh code first.
- **Deploy with Compose.** Paste or upload a compose file, name the deployment and press Check: Docker's own validator
  runs on the server, plus checks for ports in use, container names, networks (driver, bridge name, overlapping
  subnets, clashes with the server's own network), fixed IP addresses (inside the subnet, not the gateway, not taken),
  volumes, missing folders, unset variables, `$` signs in hashes and image tags. Each problem shows its line, a plain
  explanation and, where possible, a one-click fix. Deploy then pulls images with progress, starts everything and waits
  until it keeps running (and passes its health check, where it has one). Everything it makes is tagged with the
  deployment's name; stacks made by Compose or Portainer open from the container's menu (Portainer ones view-only).
- **Automatic container updates.** Per container, or one setting for all: check the registry hourly, every 6 hours,
  daily or weekly, then either **download only** (only the newest image is kept, earlier downloads nothing uses are
  deleted) or **download and redeploy** (Compose containers with `docker compose up -d`, others recreated with exactly
  the same ports, volumes, networks and settings). If the new container doesn't keep running or fails its health
  check, the old one is put back. The old image is removed only after a successful update. Every run is kept in a
  history for 90 days, and an email report can go out through your SMTP server. Public registries only.
- **fwknop port knocking.** For servers whose SSH port stays closed until a signed fwknop packet opens it. Read the
  keys from the fwknop client's QR code.
- **Phone and tablet friendly.** Light and dark themes, flat and square.

## Requirements

- **Where Pi Pilot runs:** Docker (a Raspberry Pi, a NAS, any Linux box; `linux/amd64` and `linux/arm64` images), or
  Windows with Python 3.11 or newer.
- **Each managed server:** Linux with an SSH server. For live readings: `python3` (most distributions have it).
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
port **8770**: `http://<docker-host>:8770`.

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

## Screens

| Group | Screens |
|---|---|
| Monitor | Processes (sortable, grouped, end/priority, details panel), Performance (CPU time split, caches and flaws; memory detail; disk IOPS and file system; network packets, link and Docker networks; temperature) |
| Containers | Containers with start, stop, restart, pause, logs, live stats, image update badges, automatic updates, image pull with progress, shell, Compose stacks (view, edit, deploy) with coloured stack tags |
| Network | Network And Routing (interfaces, routes, Docker networks map, speed test), Firewall |
| Manage | Health Check, Updates And Software, Services, Startup, Scheduled Tasks (cron and timers, in plain words), Storage (drives, usage, drive speed test), Backup And Restore, Users And Logins, Logs |
| System | Hardware, Overclock (Raspberry Pi only, with a trial boot that rolls back), System And Power |

Notifications (the bell) collect warnings such as under-voltage, high temperature, a container that keeps restarting,
or a failed service. Everything that changes a server asks for confirmation first.

## Security

- Admins sign in with a password **and** an authenticator code; an account made admin without one is signed out until
  it sets one up. Read Only users may skip the code. Repeated wrong tries lock the address for a while.
- **Read Only** users see only the servers an admin chooses for them (Users → ⋯ → Choose Servers…). They can't
  change anything, open a terminal, see App Settings, server accounts and sign-ins, or backups, and never get a
  server's address, port, sign-in user or fwknop settings: IP and MAC addresses are blanked in everything they're
  sent, live streams included. The server enforces all of this, not just the page.
- No server passwords are stored. The SMTP password for email reports is the one exception: it is kept encrypted
  with a key in the data folder and never sent back to the page.
- Pi Pilot never redeploys its own container unless you turn that on (it asks you to confirm, since nothing is left
  to roll it back); by default it only downloads its own new image. Secrets in command lines (tokens, passwords) are masked before they reach the page;
  Read Only users see container environment variable names only.
- Pi Pilot protects the SSH service and its own container from being stopped from its own pages.
- Keep the page on your home network, or behind a tunnel with its own sign-in. Run it as `-Lan` only on networks you
  trust.

## Data

Everything is in one folder (the `pi-pilot-data` volume, or `%LOCALAPPDATA%\PiPilot` on Windows): Pi Pilot's own SSH
key, users and sessions, the server list, each server's saved identity, keys and settings, and a few days of history.
Back it up; deleting it starts Pi Pilot fresh.

## Project layout

```
app/                 the app: Python backend (asyncio + asyncssh) and the page (static/)
  server.py          entry point
  servers.py         server list, add / edit / test, fwknop (spa.py)
  host.py, live.py   the SSH link and live readings per server
  api_*.py           one file per area: processes, containers, units, network, maintenance …
  autoupd.py         automatic container updates: settings, schedule, history (au_remote.py runs on the server)
  mailer.py          email settings and the update report
  auth.py            users, sessions, two-step sign-in
  static/            shell (tabs), app screens, sign-in page, vendor libraries (xterm.js, jsQR)
docker/              Dockerfile and docker-compose.yml
.github/workflows/   builds and publishes the image
run.ps1              one-click run on Windows
requirements.txt     asyncssh, bcrypt, segno
```
