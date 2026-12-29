FROM nvidia/cuda:12.9.0-runtime-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    GATEWAY_HOST=0.0.0.0 \
    GATEWAY_PORT=18080

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip curl ca-certificates fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app

RUN pip3 install --no-cache-dir onnxruntime pillow numpy rapidocr_onnxruntime \
    && chmod +x /app/scripts/*.sh

EXPOSE 18080

CMD ["bash", "-c", "./scripts/setup_and_download.sh && ./scripts/start_local_stack.sh"]
