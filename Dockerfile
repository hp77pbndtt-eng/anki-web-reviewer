FROM python:3.13-slim

ARG ANKI_VERSION=26.11
RUN pip install --no-cache-dir "anki==${ANKI_VERSION}" flask==3.1.3 waitress==3.0.2

# Anki's own card-display scripts (image occlusion, maths, typed answers) ship in aqt.
RUN pip download --no-cache-dir --no-deps -d /tmp/aqt "aqt==${ANKI_VERSION}" \
 && python -c "import glob, zipfile; z = zipfile.ZipFile(glob.glob('/tmp/aqt/*.whl')[0]); z.extractall('/tmp/aqt/x', [n for n in z.namelist() if n.startswith(('_aqt/data/web/js/', '_aqt/data/web/css/'))])" \
 && mkdir -p /app && mv /tmp/aqt/x/_aqt/data/web /app/anki-web && rm -r /tmp/aqt

WORKDIR /app
COPY server.py denkard.py /app/
COPY static /app/static
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8090
HEALTHCHECK --interval=60s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4)"]
CMD ["python", "server.py"]
