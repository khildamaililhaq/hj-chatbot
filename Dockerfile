FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg git cron libmagic1 && \
    mkdir -p /etc/apt/keyrings && \
    curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_20.x nodistro main" > /etc/apt/sources.list.d/nodesource.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends nodejs && \
    apt-get purge -y gnupg && \
    apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
# nanobot 0.4.x talks to providers through the OpenAI SDK and pins mcp<2.0.0;
# this replaces the old litellm + mcp 2.x combination behind the
# "cannot import name 'CacheableResult' from 'mcp.types'" error.
RUN uv pip install --system --no-cache "nanobot-ai==0.4.0" -r /app/requirements.txt

RUN mkdir -p /data/.nanobot

COPY server.py /app/server.py
COPY kirimdev_bridge.py /app/kirimdev_bridge.py
COPY templates/ /app/templates/
COPY seed/ /app/seed/
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

ENV HOME=/data
ENV PYTHONUNBUFFERED=1
ENV NANOBOT_AGENTS__DEFAULTS__WORKSPACE=/data/.nanobot/workspace

CMD ["/app/start.sh"]
