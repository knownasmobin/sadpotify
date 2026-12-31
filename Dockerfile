FROM denoland/deno:bin-2.9.10 AS deno
# One file instead of Debian's package, which adds about 100 MB of video libraries.
FROM mwader/static-ffmpeg:9.1-1@sha256:52d9dd0ea1d6521e6205634f27bb187860b1c5a4bb8f7f1279aded27184ae138 AS ffmpeg

FROM python:3.13-slim-trixie
RUN useradd --create-home app
COPY --from=deno /deno /usr/local/bin/
COPY --from=ffmpeg /ffmpeg /usr/local/bin/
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
