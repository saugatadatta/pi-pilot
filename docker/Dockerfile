# Pi Pilot - server image (built by .github/workflows/docker-image.yml for linux/amd64 and linux/arm64).
# Build context: the repository root  ->  docker build -f docker/Dockerfile .
# The app runs here; everything it does on a server goes through SSH. Servers are added in App Settings.
# the official python image, through Google's copy of Docker Hub (no Docker Hub pull limits on shared builders)
FROM mirror.gcr.io/library/python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIPILOT_DATA=/data \
    PIPILOT_BIND=0.0.0.0 \
    PIPILOT_LISTEN=8770

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# pip isn't needed once the three libraries are in, and its own bundled copies of urllib3, msgpack and setuptools
# only show up as old in image scans: it goes, with the bundled copy Python keeps to reinstall it
RUN pip install --no-cache-dir -r requirements.txt \
 && pip uninstall -y pip \
 && rm -rf /usr/local/lib/python3*/ensurepip \
 && useradd --system --uid 10001 --home-dir /app --no-create-home --shell /usr/sbin/nologin pipilot \
 && mkdir -p /data \
 && chown pipilot:pipilot /data \
 && chmod 700 /data

COPY app ./

# the commit this image was built from, shown in About
ARG PIPILOT_BUILD=""
ENV PIPILOT_BUILD=$PIPILOT_BUILD

# Never runs as root inside the container. A new named volume takes the owner of the folder it is mounted on (set above).
USER pipilot
VOLUME ["/data"]
EXPOSE 8770

# Only checks that the web app answers.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/login', timeout=4).status == 200 else 1)"

CMD ["python", "server.py"]
