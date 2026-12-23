"""Pi Pilot's version, shown in About and sent with every page. Raise it for each release and tag the commit vX.Y.Z."""
import os
import platform

VERSION = "1.0.28"
LICENSE = "MIT"
REPO = "https://github.com/saugatadatta/pi-pilot"
# the commit the image was built from (set by the image build); empty when run from a checkout
BUILD = (os.environ.get("PIPILOT_BUILD") or "").strip()[:12]


def about():
    return {"name": "Pi Pilot", "version": VERSION, "build": BUILD, "license": LICENSE, "repo": REPO,
            "python": platform.python_version(),
            "libraries": [["asyncssh", "SSH to every server", "EPL 2.0 or GPL 2.0+"],
                          ["bcrypt", "Private keys with a passphrase", "Apache 2.0"],
                          ["segno", "QR code for two-step sign-in", "BSD 3-Clause"],
                          ["xterm.js", "The terminal", "MIT"],
                          ["jsQR", "Reading fwknop QR images", "Apache 2.0"]],
            # the community app lists +Deploy -> From Template reads (downloaded, never bundled)
            "templates": [["pi-hosted", "By novaspirit, for the Raspberry Pi", "https://github.com/novaspirit/pi-hosted",
                           "Thank you for making self-hosting on a Raspberry Pi this easy."],
                          ["LinuxServer.io", "By Technorabilia, LinuxServer.io data",
                           "https://github.com/technorabilia/portainer-templates",
                           "Thank you for images that are kept up to date and simply work."],
                          ["Portainer", "Portainer's own list", "https://github.com/portainer/templates",
                           "Thank you for the template format the whole community builds on."],
                          ["Lissy93", "By Lissy93, gathered from many sources", "https://github.com/Lissy93/portainer-templates",
                           "Thank you for gathering hundreds of apps in one place."]]}
