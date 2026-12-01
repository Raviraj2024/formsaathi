FROM debian:bookworm-slim AS builder
ARG ROCMFPX_REF=8a705e2f7
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates cmake build-essential && rm -rf /var/lib/apt/lists/*
RUN git clone --filter=blob:none https://github.com/HarshaVardhan3002/ROCmFPX.git /src/ROCmFPX \
    && cd /src/ROCmFPX \
    && git checkout "$ROCMFPX_REF" \
    && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_OPENMP=ON \
    && cmake --build build --target llama-tts -j2

FROM python:3.12.8-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv/tts
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY tts_service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=builder /src/ROCmFPX/build/bin/llama-tts /usr/local/bin/llama-tts
COPY --from=builder /src/ROCmFPX/build/bin/*.so* /usr/local/lib/
RUN ldconfig
COPY tts_service ./tts_service
RUN addgroup --system maya && adduser --system --ingroup maya maya \
    && mkdir -p /models /audio_cache/tmp \
    && chown -R maya:maya /srv/tts /models /audio_cache
USER maya
EXPOSE 8001
CMD ["uvicorn","tts_service.main:app","--host","0.0.0.0","--port","8001"]
