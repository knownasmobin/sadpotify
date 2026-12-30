FROM denoland/deno:bin-2.9.10 AS deno

FROM python:3.13-slim-trixie
RUN apt-get update \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=5 ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home app
COPY --from=deno /deno /usr/local/bin/deno
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/home/app \
    DATA_DIR=/data OVERLAY_HOST=0.0.0.0 KICK_LOGIN_HOST=0.0.0.0
VOLUME /data
EXPOSE 8787 8788
# Python only shuts down cleanly on Ctrl+C's signal.
STOPSIGNAL SIGINT
# Files put into /data can belong to anyone, so take them over, then drop root.
CMD ["sh", "-c", "chown -R app:app /data && exec setpriv --reuid=app --regid=app --init-groups python bot.py"]
