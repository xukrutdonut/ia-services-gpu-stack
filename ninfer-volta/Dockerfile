# ninfer-volta (drcain1/ninfer-volta, rama volta): motor de produccion V100 :8090
# El binario se compila aparte (CUDA 12.8, sm_70) en ~/workspace/ninfer-volta y se
# monta en /opt/ninfer (build/v100-release). La imagen solo aporta las libs de runtime.
FROM nvidia/cuda:12.8.1-devel-ubuntu24.04
RUN apt-get update && apt-get install -y --no-install-recommends \
      libavformat60 libavcodec60 libavutil58 libswscale7 \
      liburing2 libhwloc15 libjpeg-turbo8 libcurl4t64 ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/ninfer
