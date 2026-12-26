FROM python:3.12-slim

ARG INSTALL_EXTRAS=docs
ARG INSTALL_CHROMIUM=0

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    COSMOS_MCP_WORKSPACE=/workspace \
    COSMOS_MCP_STATE_DIR=/state \
    LOCALPC_MCP_STATE_DIR=/state \
    HOME=/home/cosmos \
    COSMOS_BIND_HOST=0.0.0.0 \
    COSMOS_PORT=8096 \
    COSMOS_NO_TRAY=1

RUN apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
      ca-certificates \
      openssh-client \
      git \
      ripgrep && \
    if [ "${INSTALL_CHROMIUM}" = "1" ]; then \
      apt-get install -y --no-install-recommends chromium fonts-noto-cjk; \
    fi && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip install --no-cache-dir --upgrade "pip>=24.3.1" "setuptools>=78.1.1" && \
    groupadd -g 1000 cosmos && \
    useradd -m -u 1000 -g 1000 -s /bin/bash cosmos && \
    python -m venv /opt/venv && \
    mkdir -p /app /workspace /state && \
    chown -R 1000:1000 /opt/venv /app /workspace /state

COPY docker/entrypoint.sh /usr/local/bin/cosmos-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/cosmos-entrypoint.sh && \
    chmod 0755 /usr/local/bin/cosmos-entrypoint.sh

USER 1000:1000
WORKDIR /app
COPY --chown=1000:1000 pyproject.toml README.md LICENSE /app/
COPY --chown=1000:1000 src /app/src
COPY --chown=1000:1000 host_skills /app/host_skills

RUN /opt/venv/bin/python -m pip install --no-cache-dir --upgrade "pip>=24.3.1" "setuptools>=78.1.1" && \
    /opt/venv/bin/python -m pip install --no-cache-dir ".[${INSTALL_EXTRAS}]"

VOLUME ["/workspace", "/state", "/home/cosmos"]
EXPOSE 8096

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-B", "-c", "import os, urllib.request; p = os.environ.get('COSMOS_PORT', '8096'); urllib.request.urlopen(f'http://127.0.0.1:{p}/healthz', timeout=3)"]

ENTRYPOINT ["/usr/local/bin/cosmos-entrypoint.sh"]
