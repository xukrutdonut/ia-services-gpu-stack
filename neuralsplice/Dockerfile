# syntax=docker/dockerfile:1
# NeuralSplice 1.1.0 — imagen local con el plano de control Python + nativos
# (splice-core, splice-engine-door, lsp1) y el worker gestionado de llama.cpp
# (llama.cpp parcheado en el pin verificado + ls-worker-llamacpp + ls-tokenizer).
# Backend CPU: suficiente para probar routed/managed decode en contenedor.

FROM python:3.12-slim-bookworm AS base

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential cmake git curl xz-utils ca-certificates libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# Zig 0.17.1 (exigido por splice-core / splice-engine-door)
ARG ZIG_VERSION=0.17.1
ARG ZIG_SHA256=3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a
RUN curl -fsSL "https://ziglang.org/download/${ZIG_VERSION}/zig-x86_64-linux-${ZIG_VERSION}.tar.xz" -o /tmp/zig.tar.xz \
 && echo "${ZIG_SHA256}  /tmp/zig.tar.xz" | sha256sum -c - \
 && mkdir -p /opt/zig \
 && tar -xJf /tmp/zig.tar.xz --strip-components=1 -C /opt/zig \
 && ln -sf /opt/zig/zig /usr/local/bin/zig \
 && rm /tmp/zig.tar.xz \
 && zig version

WORKDIR /opt/neuralsplice
COPY . .

# Venv con los cuatro paquetes del repo, en editable (el door resuelve binarios
# y fuentes relativos al checkout).
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
 && /opt/venv/bin/pip install --no-cache-dir -e ./composer -e ./layer-splice ./spec-fabric ./xkv-bridge \
 && /opt/venv/bin/pip install --no-cache-dir openvino

ENV PATH="/opt/venv/bin:/opt/neuralsplice/layer-splice/native:/opt/neuralsplice/layer-splice/native/splice-core/zig-out/bin:${PATH}"

# Nativos de Python/layer-splice + servidor nativo Zig + door
RUN make -C layer-splice/native \
 && (cd layer-splice/native/splice-core && zig build -Doptimize=ReleaseFast) \
 && python -c "from hccomposer.cli import _engine_door; print('engine-door:', _engine_door())"

# llama.cpp en el pin verificado por NeuralSplice + parche + build CPU
ARG LLAMA_CPP_PIN=fb8774a79f7138415cb6d48d5fc85c632bfcdc0f
RUN git init /opt/llama.cpp \
 && git -C /opt/llama.cpp remote add origin https://github.com/ggml-org/llama.cpp.git \
 && git -C /opt/llama.cpp fetch --depth 1 origin "${LLAMA_CPP_PIN}" \
 && git -C /opt/llama.cpp checkout FETCH_HEAD \
 && git -C /opt/llama.cpp apply /opt/neuralsplice/layer-splice/native/llama-ls-partial.patch \
 && cmake -S /opt/llama.cpp -B /opt/llama.cpp/build-ls \
      -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=OFF \
 && cmake --build /opt/llama.cpp/build-ls --target llama-common llama-server -j"$(nproc)" \
 && make -C layer-splice/native ls-worker-llamacpp ls-tokenizer \
      LLAMA_SRC=/opt/llama.cpp LLAMA_BUILD=/opt/llama.cpp/build-ls

ENV LLAMA_SRC=/opt/llama.cpp \
    LLAMA_BUILD=/opt/llama.cpp/build-ls \
    LS_LLAMA_SERVER_BIN=/opt/llama.cpp/build-ls/bin/llama-server \
    SPLICE_STATE_DIR=/var/lib/neuralsplice/state \
    HF_HUB_OFFLINE=1 \
    PYTHONUNBUFFERED=1

VOLUME ["/var/lib/neuralsplice/state", "/models"]
EXPOSE 18092

ENTRYPOINT ["splice"]
CMD ["--help"]
