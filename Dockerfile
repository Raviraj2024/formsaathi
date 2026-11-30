FROM python:3.12.8-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv/formsaathi

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin poppler-utils \
    fonts-noto-core fontconfig \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY assets ./assets
RUN mkdir -p app/static/fonts \
    && cp "$(fc-match -f '%{file}' 'Noto Sans:style=Regular' | head -1)" app/static/fonts/NotoSans-Regular.ttf \
    && cp "$(fc-match -f '%{file}' 'Noto Sans:style=Bold' | head -1)" app/static/fonts/NotoSans-Bold.ttf \
    && cp "$(fc-match -f '%{file}' 'Noto Sans Devanagari:style=Regular' | head -1)" app/static/fonts/NotoSansDevanagari-Regular.ttf

FROM base AS test
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
ENV DATA_DIR=/tmp/formsaathi-test-data DATABASE_PATH=/tmp/formsaathi-test-data/test.db UPLOAD_DIR=/tmp/formsaathi-test-uploads AUDIO_CACHE_DIR=/tmp/formsaathi-test-audio DEMO_MODE=true
CMD ["pytest","-q"]

FROM base AS production
RUN addgroup --system formsaathi && adduser --system --ingroup formsaathi formsaathi \
    && mkdir -p /data /uploads /audio_cache \
    && chown -R formsaathi:formsaathi /srv/formsaathi /data /uploads /audio_cache
USER formsaathi
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--proxy-headers"]
