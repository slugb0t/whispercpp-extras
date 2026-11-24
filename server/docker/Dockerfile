# whisper-server built unchanged from an official whisper.cpp release tag, for CPU, NVIDIA (CUDA)
# or Vulkan (AMD, Intel). Used by compose.yaml next to this file; see docs/server-setup.md.
# The build context is the server/ folder (it also packages whisper-model-fetch).

ARG BACKEND=cpu
ARG UBUNTU=24.04
ARG CUDA=12.9.1

# ---------- build ----------
FROM ubuntu:${UBUNTU} AS build-cpu
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ENV BACKEND_FLAGS=""

FROM build-cpu AS build-vulkan
RUN apt-get update && apt-get install -y --no-install-recommends libvulkan-dev glslc \
    && rm -rf /var/lib/apt/lists/*
ENV BACKEND_FLAGS="-DGGML_VULKAN=ON"

FROM nvidia/cuda:${CUDA}-devel-ubuntu${UBUNTU} AS build-cuda
RUN apt-get update && apt-get install -y --no-install-recommends cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# GPU generations to build for: 75 RTX 20xx, 86 RTX 30xx, 89 RTX 40xx, 120 RTX 50xx (more = slower build)
ARG CUDA_ARCH="75;86;89;120"
ENV BACKEND_FLAGS="-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=${CUDA_ARCH}"

FROM build-${BACKEND} AS build
ARG WHISPER_CPP_VERSION
# ON: tuned for this machine's CPU (build where it runs). OFF: runs on any x86-64 CPU.
ARG NATIVE=ON
RUN test -n "$WHISPER_CPP_VERSION" || { echo "set WHISPER_CPP_VERSION (a release tag such as v1.9.5)"; exit 1; }
RUN git clone --depth 1 --branch "$WHISPER_CPP_VERSION" https://github.com/ggml-org/whisper.cpp /src
WORKDIR /src
RUN cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=${NATIVE} -DBUILD_SHARED_LIBS=OFF \
        -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_SERVER=ON -DWHISPER_SDL2=OFF \
        ${BACKEND_FLAGS} \
    && cmake --build build -j"$(nproc)" --target whisper-server

# ---------- run ----------
FROM ubuntu:${UBUNTU} AS run-cpu
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

FROM run-cpu AS run-vulkan
RUN apt-get update && apt-get install -y --no-install-recommends libvulkan1 mesa-vulkan-drivers \
    && rm -rf /var/lib/apt/lists/*

FROM nvidia/cuda:${CUDA}-runtime-ubuntu${UBUNTU} AS run-cuda
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

FROM run-${BACKEND} AS server
ARG WHISPER_CPP_VERSION
LABEL org.opencontainers.image.title="whisper-server" \
      org.opencontainers.image.description="whisper.cpp ${WHISPER_CPP_VERSION}, built unchanged from the release tag"
COPY --from=build /src/build/bin/whisper-server /usr/local/bin/whisper-server
RUN useradd --system --uid 10001 --home-dir /models --shell /usr/sbin/nologin whisper \
    && mkdir /models && chown whisper /models
USER whisper
EXPOSE 8080
ENTRYPOINT ["whisper-server"]

# ---------- model download (one-shot, small) ----------
FROM debian:trixie-slim AS fetch
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home-dir /models --shell /usr/sbin/nologin whisper \
    && mkdir /models && chown whisper /models
COPY whisper-model-fetch /usr/local/bin/whisper-model-fetch
USER whisper
ENV WHISPER_MODELS_DIR=/models
ENTRYPOINT ["whisper-model-fetch"]
