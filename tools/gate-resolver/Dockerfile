# RLSBB+ protected.to gate resolver, for any host with Docker.
# EXPERIMENTAL: the container's Chrome did not pass the gate's Cloudflare
# refresh in testing. The direct host Chrome path (run.sh) is the verified one.
# Real Chrome under Xvfb; no display or Chrome install on the host is needed.
FROM python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    GATE_BROWSER_WAIT=90 \
    GATE_WARM_CHECK=300 \
    GATE_WARM_AFTER=1200 \
    GATE_CHROME_PROFILE=/data/chrome-profile \
    GATE_SESSION_FILE=/data/session.json \
    GATE_CODES_FILE=/data/codes.json

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        fonts-liberation \
        gnupg \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libatspi2.0-0 \
        libcairo2 \
        libcups2 \
        libdbus-1-3 \
        libdrm2 \
        libexpat1 \
        libgbm1 \
        libglib2.0-0 \
        libgomp1 \
        libgtk-3-0 \
        libnspr4 \
        libnss3 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libx11-6 \
        libx11-xcb1 \
        libxcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxext6 \
        libxfixes3 \
        libxkbcommon0 \
        libxrandr2 \
        wget \
        xauth \
        xdg-utils \
        xvfb \
    && wget -q -O /tmp/google-chrome.deb \
        https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/google-chrome.deb \
    && rm -f /tmp/google-chrome.deb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY resolver.py .
COPY entrypoint.sh .
RUN python -m py_compile resolver.py \
    && chmod +x entrypoint.sh \
    && mkdir -p /data \
    && chmod 700 /data

VOLUME ["/data"]
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=4)"

# The container's only public port. Bind inside the container; publish it on
# the host's LAN interface and keep it off the internet (the service has no
# authentication).
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["--bind", "0.0.0.0", "--port", "8790"]
