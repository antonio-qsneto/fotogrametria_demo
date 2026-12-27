FROM debian:bookworm-slim AS openmvs-build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake ninja-build git ca-certificates libeigen3-dev \
    libboost-iostreams-dev libboost-program-options-dev libboost-system-dev \
    libboost-serialization-dev libcgal-dev libopencv-dev \
    libjpeg-dev libpng-dev libtiff-dev \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch 2023.12 https://github.com/cnr-isti-vclab/vcglib.git /src/vcg \
    && git clone --depth 1 --branch v2.3.0 https://github.com/cdcseacave/openMVS.git /src/openmvs \
    && cmake -S /src/openmvs -B /build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DVCG_ROOT=/src/vcg \
        -DCMAKE_EXE_LINKER_FLAGS=-Wl,--as-needed \
        -DOpenMVS_USE_CUDA=OFF -DOpenMVS_USE_OPENGL=OFF -DOpenMVS_USE_OPENMP=ON \
        -DOpenMVS_USE_PYTHON=OFF -DOpenMVS_USE_BREAKPAD=OFF -DOpenMVS_ENABLE_TESTS=OFF \
    && cmake --build /build --parallel 2 --target InterfaceCOLMAP DensifyPointCloud \
    && mkdir /install \
    && find /build -type f \( -name InterfaceCOLMAP -o -name DensifyPointCloud \) \
        -exec install -s -t /install {} + \
    && test -x /install/InterfaceCOLMAP && test -x /install/DensifyPointCloud

FROM debian:bookworm-slim AS pipeline

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 QT_QPA_PLATFORM=offscreen HOME=/tmp \
    CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=2 OMP_THREAD_LIMIT=2 \
    OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 BLIS_NUM_THREADS=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates python3 python3-venv colmap=3.8-1 \
    libboost-iostreams1.74.0 libboost-program-options1.74.0 libboost-system1.74.0 \
    libboost-serialization1.74.0 libgomp1 libmpfr6 libgmp10 libgmpxx4ldbl \
    libjpeg62-turbo libpng16-16 libtiff6 \
    libopencv-calib3d406 libopencv-highgui406 libopencv-imgcodecs406 \
    libopencv-video406 libopencv-videoio406 \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv

COPY --from=openmvs-build /install/ /usr/local/bin/
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY main.py ./
USER 1000:1000
RUN python main.py --check-tools
LABEL org.opencontainers.image.authors="Antonio Neto <prof.antonioqsneto@gmail.com>"
ENTRYPOINT ["python", "/app/main.py"]

FROM pipeline AS web
USER root
COPY web/requirements.txt /app/web-requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /app/web-requirements.txt
COPY web/server.py /app/server.py
RUN python - <<'PY'
import io
from pathlib import Path
import tarfile
import urllib.request

assets = {
    "https://registry.npmjs.org/three/-/three-0.180.0.tgz": {
        "build/three.module.js": "three.module.js",
        "build/three.core.js": "three.core.js",
        "examples/jsm/controls/OrbitControls.js": "OrbitControls.js",
        "LICENSE": "three-LICENSE",
    },
    "https://registry.npmjs.org/@fontsource/ibm-plex-mono/-/ibm-plex-mono-5.2.7.tgz": {
        "files/ibm-plex-mono-latin-400-normal.woff2": "ibm-plex-mono-400.woff2",
        "files/ibm-plex-mono-latin-600-normal.woff2": "ibm-plex-mono-600.woff2",
        "LICENSE": "ibm-plex-mono-LICENSE",
    },
}
vendor = Path("/app/static/vendor")
vendor.mkdir(parents=True)
for url, files in assets.items():
    with urllib.request.urlopen(url, timeout=60) as response:
        with tarfile.open(fileobj=io.BytesIO(response.read()), mode="r:gz") as archive:
            for source, target in files.items():
                (vendor / target).write_bytes(archive.extractfile(f"package/{source}").read())
PY
COPY web/static/ /app/static/
USER 1000:1000
ENTRYPOINT ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
