"""Local FastAPI wrapper for the unchanged photogrammetry CLI."""

import asyncio
import argparse
from contextlib import asynccontextmanager
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware


ROOT = Path("/output")
JOBS = ROOT / "web" / "jobs"
STATIC = Path(__file__).with_name("static")
MAX_UPLOAD = 2 * 1024**3
MAX_PREVIEW = 200_000
RUNNING = {"running", "cancelling"}
GIB = 1024**3
PRESETS = {
    "fast": {"fps": 2, "resolution": 960, "threads": 2, "features": 2048,
             "dense_size": 480, "dense_level": 2, "dense_views": 3, "fuse_views": 2, "geometric_iters": 0},
    "balanced": {"fps": 2, "resolution": 1280, "threads": 2, "features": 4096,
                 "dense_size": 640, "dense_level": 1, "dense_views": 4, "fuse_views": 2, "geometric_iters": 1},
    "quality": {"fps": 4, "resolution": 1280, "threads": 2, "features": 6144,
                "dense_size": 960, "dense_level": 0, "dense_views": 5, "fuse_views": 3, "geometric_iters": 2},
}
CLI_FLAGS = {
    "fps": "--fps", "resolution": "--max-size", "threads": "--threads",
    "features": "--features", "dense_size": "--dense-size", "dense_level": "--dense-level",
    "dense_views": "--dense-views", "fuse_views": "--fuse-views", "geometric_iters": "--geometric-iters",
}
POINT_DTYPE = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
                        ("red", "u1"), ("green", "u1"), ("blue", "u1")])
COLUMN_TYPES = {"float": "<f4", "float32": "<f4", "uchar": "u1", "uint8": "u1"}
DENSE_PROGRESS = (
    ("Estimated depth-maps", "Estimando mapas de profundidade", 0.0, 0.55),
    ("Geometric-consistent estimated depth-maps", "Verificando consistência geométrica", 0.55, 0.25),
    ("Filtered depth-maps", "Filtrando mapas", 0.8, 0.09),
    ("Fused depth-maps", "Fundindo pontos", 0.89, 0.09),
)
jobs = {}
active_task = None
child = None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fps: float = Field(default=2, ge=0.1, le=30)
    resolution: int = Field(default=1280, ge=320, le=1280)
    threads: int = Field(default=2, ge=1, le=2)
    features: int = Field(default=4096, ge=256, le=8192)
    dense_size: int = Field(default=640, ge=320, le=1280)
    dense_level: int = Field(default=1, ge=0, le=3)
    dense_views: int = Field(default=4, ge=2, le=12)
    fuse_views: int = Field(default=2, ge=2, le=5)
    geometric_iters: int = Field(default=1, ge=0, le=4)
    output_format: Literal["ply", "xyz"] = "ply"


def job_dir(job):
    return JOBS / job["id"]


def save(job):
    path = job_dir(job) / "job.json"
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


def get_job(job_id):
    if job_id not in jobs:
        raise HTTPException(404, "Trabalho não encontrado.")
    return jobs[job_id]


def current_elapsed(job):
    return round(time.time() - job["started_at"] + job["elapsed_base"], 1) if job["status"] in RUNNING else job["elapsed"]


def snapshot(job):
    return {**job, "elapsed": current_elapsed(job)}


def update_progress(job, line):
    is_pipeline = bool(re.match(r"^\d{4}-\d{2}-\d{2} .+ (INFO|WARNING|ERROR) ", line))
    if is_pipeline:
        if match := re.search(r"\[(\d)/7\] (.+)", line):
            stage, message = int(match[1]), match[2]
            if "Tempo da etapa:" in message:
                job["progress"] = stage / 7
            else:
                recovered = "Checkpoint recuperado" in message
                job.update(stage=stage, phase=message.split(". ")[0].rstrip("."),
                           progress=(stage if recovered else stage - 1) / 7)
        if match := re.search(r"(\d+) quadros aceitos de", line):
            job["metrics"]["frames"] = int(match[1])
        if match := re.search(r"selecionado com (\d+)/(\d+) câmeras", line):
            job["metrics"].update(registered=int(match[1]), frames=int(match[2]))
        if match := re.search(r"/([^/]+\.ply) \((\d+) vértices\)", line):
            job["result_file"] = match[1]
            job["metrics"]["points"] = int(match[2])
        if " ERROR " in line:
            job["error"] = line.split(" ERROR ", 1)[1]
    elif job["stage"] == 2:
        if match := re.search(r"Processed file \[(\d+)/(\d+)\]", line):
            job["progress"] = (1 + 0.95 * int(match[1]) / max(1, int(match[2]))) / 7
    elif job["stage"] == 7:
        for prefix, label, start_at, span in DENSE_PROGRESS:
            if line.startswith(prefix) and (match := re.search(r"(\d+(?:\.\d+)?)%", line)):
                fraction = min(float(match[1]), 100) / 100
                job.update(phase=f"{label} · {match[1]}%",
                           progress=max(job["progress"], (6 + start_at + span * fraction) / 7))
                break


async def run(job):
    global child
    directory = job_dir(job)
    command = [sys.executable, "/app/main.py", str(directory / "video.mp4"),
               "--work-dir", str(directory / "work"), "--output-dir", str(directory / "results")]
    for key, flag in CLI_FLAGS.items():
        command.extend((flag, str(job["settings"][key])))
    try:
        child = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        if job["status"] == "cancelling" and child.returncode is None:
            child.terminate()
        pending = b""
        last_save = 0.0
        with (directory / "run.log").open("ab", buffering=0) as log:
            log.write(b"\n")
            while chunk := await child.stdout.read(16384):
                log.write(chunk)
                *lines, pending = re.split(rb"[\r\n]+", pending + chunk)
                for line in lines:
                    update_progress(job, line.decode("utf-8", "replace"))
                if time.monotonic() - last_save >= 0.5:
                    job["elapsed"] = current_elapsed(job)
                    save(job)
                    last_save = time.monotonic()
            if pending:
                update_progress(job, pending.decode("utf-8", "replace"))
        status = await child.wait()
        job["elapsed"] = current_elapsed(job)
        if job["status"] == "cancelling" or status == 130:
            job["status"] = "cancelled"
        elif status == 0 and job["result_file"] and (directory / "results" / job["result_file"]).is_file():
            job.update(status="completed", stage=7, progress=1.0, phase="Reconstrução concluída", error=None)
        else:
            job["status"] = "failed"
            job["error"] = job["error"] or f"O pipeline terminou com código {status}. Consulte os logs."
    except OSError as exc:
        job.update(status="failed", error=str(exc))
    finally:
        child = None
        save(job)


def start(job):
    global active_task
    if active_task and not active_task.done():
        raise HTTPException(409, "Já existe um processamento ativo.")
    job.update(status="running", started_at=time.time(), elapsed_base=job["elapsed"],
               stage=0, progress=0, phase="Verificando ferramentas", error=None)
    save(job)
    active_task = asyncio.create_task(run(job))


@asynccontextmanager
async def lifespan(_app):
    JOBS.mkdir(parents=True, exist_ok=True)
    with (JOBS / ".server.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in JOBS.glob("*/job.json"):
            job = json.loads(path.read_text(encoding="utf-8"))
            if job["status"] in RUNNING:
                job.update(status="interrupted", error="O serviço foi interrompido. Use Retomar.")
                save(job)
            jobs[job["id"]] = job
        yield
        if active_task and not active_task.done():
            if child and child.returncode is None:
                child.send_signal(signal.SIGTERM)
            await active_task


app = FastAPI(title="Fotogrametria local", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def same_origin_actions(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and origin != f"http://{request.headers.get('host')}":
        return PlainTextResponse("Origem externa não autorizada.", status_code=403)
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/presets")
def presets():
    return PRESETS


def cgroup_limit(name):
    try:
        return (Path("/sys/fs/cgroup") / name).read_text().strip()
    except OSError:
        return ""


@app.get("/api/system")
def system():
    cpus = len(os.sched_getaffinity(0))
    quota = cgroup_limit("cpu.max").split()
    if len(quota) == 2 and quota[0].isdigit():
        cpus = min(cpus, int(quota[0]) / int(quota[1]))
    else:
        quota_v1 = cgroup_limit("cpu/cpu.cfs_quota_us")
        period_v1 = cgroup_limit("cpu/cpu.cfs_period_us")
        if quota_v1.isdigit() and period_v1.isdigit() and int(period_v1):
            cpus = min(cpus, int(quota_v1) / int(period_v1))

    memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    limit = cgroup_limit("memory.max") or cgroup_limit("memory/memory.limit_in_bytes")
    if limit.isdigit():
        memory = min(memory, int(limit))
    disk = shutil.disk_usage(ROOT).free
    kernel = platform.release()
    return {
        "environment": "Docker Linux · WSL 2" if "microsoft" in kernel.lower() else "Docker Linux",
        "architecture": platform.machine(),
        "cpus": cpus,
        "memory_gib": round(memory / GIB, 1),
        "disk_free_gib": round(disk / GIB, 1),
        "writable": os.access(ROOT, os.W_OK),
        "recommended": {"cpus": 2, "memory_gib": 5, "disk_free_gib": 15},
    }


@app.get("/api/jobs")
async def list_jobs():
    return sorted((snapshot(job) for job in jobs.values()), key=lambda job: job["created_at"], reverse=True)


@app.post("/api/jobs", status_code=202)
async def upload(request: Request, name: str):
    if active_task and not active_task.done():
        raise HTTPException(409, "Já existe um processamento ativo.")
    if not name.lower().endswith(".mp4"):
        raise HTTPException(422, "Selecione um arquivo MP4.")
    try:
        settings = Settings.model_validate_json(request.headers.get("x-settings", "{}"))
    except ValidationError as exc:
        raise HTTPException(422, "Parâmetros inválidos. Confira os limites do formulário.") from exc
    if settings.fuse_views > settings.dense_views + 1 or settings.dense_size > settings.resolution:
        raise HTTPException(422, "Confira a resolução densa e o número de vistas.")
    job_id = uuid4().hex
    directory = JOBS / job_id
    directory.mkdir()
    path = directory / "video.mp4"
    size = 0
    signature = b""
    job = {"id": job_id, "name": name.replace("\\", "/").rsplit("/", 1)[-1][:160],
           "settings": settings.model_dump(), "created_at": time.time(), "elapsed": 0,
           "metrics": {}, "result_file": None}
    try:
        with path.open("wb") as video:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "O tamanho máximo é 2 GiB.")
                if len(signature) < 64:
                    signature += chunk[:64 - len(signature)]
                video.write(chunk)
        if size < 16 or b"ftyp" not in signature:
            raise HTTPException(422, "O arquivo não contém um cabeçalho MP4 válido.")
        start(job)
        jobs[job_id] = job
    finally:
        if job_id not in jobs:
            shutil.rmtree(directory)
    return snapshot(job)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel(job_id: str):
    job = get_job(job_id)
    if job["status"] == "running":
        job["status"] = "cancelling"
        save(job)
        if child and child.returncode is None:
            child.send_signal(signal.SIGTERM)
    return snapshot(job)


@app.post("/api/jobs/{job_id}/resume", status_code=202)
async def resume(job_id: str):
    job = get_job(job_id)
    if job["status"] not in {"cancelled", "interrupted", "failed"}:
        raise HTTPException(409, "Este trabalho não está pendente de retomada.")
    start(job)
    return snapshot(job)


@app.get("/api/jobs/{job_id}/events")
async def events(job_id: str, request: Request):
    job = get_job(job_id)

    async def stream():
        while not await request.is_disconnected():
            data = json.dumps(snapshot(job), ensure_ascii=False)
            yield f"data: {data}\n\n"
            if job["status"] not in RUNNING:
                break
            await asyncio.sleep(0.7)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{job_id}/log")
def logs(job_id: str, full: bool = False):
    job = get_job(job_id)
    path = job_dir(job) / "run.log"
    if not path.is_file():
        return PlainTextResponse("")
    if full:
        return FileResponse(path, filename=f"{job_id}.log", media_type="text/plain")
    limit = 24_000 if job["status"] in RUNNING else 128_000
    with path.open("rb") as file:
        offset = max(0, path.stat().st_size - limit)
        file.seek(offset)
        if offset:
            file.readline(limit)
        notice = "Trecho mais recente. Use Baixar log para ver o arquivo completo.\n\n" if offset else ""
        return PlainTextResponse(notice + file.read(limit).decode("utf-8", "replace").replace("\r", "\n"))


def ply_layout(path):
    with path.open("rb") as stream:
        if stream.readline(256).strip() != b"ply" or stream.readline(256).split() != [
            b"format", b"binary_little_endian", b"1.0"
        ]:
            raise ValueError("Formato PLY incompatível.")
        fields = []
        count = 0
        for _ in range(64):
            words = stream.readline(1024).decode("ascii").split()
            if words and words[0] in {"comment", "obj_info"}:
                continue
            if words[:2] == ["element", "vertex"] and not count:
                count = int(words[2])
            elif len(words) == 3 and words[0] == "property":
                fields.append((words[2], COLUMN_TYPES[words[1]]))
            elif words == ["end_header"]:
                dtype = np.dtype(fields)
                offset = stream.tell()
                if count > 0 and set(POINT_DTYPE.names) <= set(dtype.names) and path.stat().st_size == offset + count * dtype.itemsize:
                    return count, dtype, offset
                break
            else:
                break
    raise ValueError("Nuvem sem coordenadas RGB ou arquivo incompleto.")


def legacy_metrics(path, count):
    metrics = {"points": count}
    log = ROOT / "work" / path.stem / "pipeline.log"
    if log.is_file():
        with log.open("rb") as file:
            file.seek(max(0, log.stat().st_size - 128000))
            content = file.read().decode("utf-8", "replace")
        if match := re.search(r"selecionado com (\d+)/(\d+) câmeras", content):
            metrics.update(registered=int(match[1]), frames=int(match[2]))
        if match := re.search(r"Tempo total desta execução: ([\d.]+) s", content):
            metrics["elapsed"] = float(match[1])
    return metrics


def result_path(result_id):
    if result_id.startswith("local-"):
        stem = result_id[6:]
        if re.fullmatch(r"[\w-]{1,120}", stem):
            path = ROOT / (stem + ".ply")
            if path.is_file():
                return path
    elif result_id in jobs:
        job = jobs[result_id]
        if job["status"] == "completed" and job["result_file"]:
            path = job_dir(job) / "results" / job["result_file"]
            if path.is_file():
                return path
    raise HTTPException(404, "Reconstrução não encontrada.")


@app.get("/api/result")
def latest_result():
    items = []
    for path in ROOT.glob("*.ply"):
        try:
            count, _, _ = ply_layout(path)
        except (OSError, ValueError, KeyError):
            continue
        items.append({"id": "local-" + path.stem, "name": path.name, "created_at": path.stat().st_mtime,
                      "metrics": legacy_metrics(path, count), "format": "ply"})
    for job in jobs.copy().values():
        if job["status"] == "completed":
            path = job_dir(job) / "results" / job["result_file"]
            if path.is_file():
                items.append({"id": job["id"], "name": job["name"], "created_at": path.stat().st_mtime,
                              "metrics": {**job["metrics"], "elapsed": job["elapsed"]},
                              "format": job["settings"]["output_format"]})
    return max(items, key=lambda item: item["created_at"], default=None)


def open_points(path):
    try:
        count, dtype, offset = ply_layout(path)
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, "Arquivo PLY incompatível.") from exc
    return np.memmap(path, mode="r", dtype=dtype, offset=offset, shape=(count,))


@app.get("/api/results/{result_id}/points")
def preview_points(result_id: str):
    points = open_points(result_path(result_id))
    size = min(MAX_PREVIEW, len(points))
    indices = np.arange(size, dtype=np.int64) * len(points) // size
    # Permuta a amostra de forma reproduzível para o controle de quantidade manter cobertura espacial.
    np.random.default_rng(8).shuffle(indices)
    preview = np.empty(size, dtype=POINT_DTYPE)
    for name in POINT_DTYPE.names:
        preview[name] = points[name][indices]
    return Response(preview.tobytes(), media_type="application/octet-stream",
                    headers={"X-Point-Count": str(size)})


@app.get("/api/results/{result_id}/download")
def download(result_id: str, format: Literal["ply", "xyz"] = "ply"):
    path = result_path(result_id)
    if format == "ply":
        return FileResponse(path, filename=path.name)
    points = open_points(path)

    def export():
        for offset in range(0, len(points), 8192):
            block = points[offset:offset + 8192]
            lines = ("%.8g %.8g %.8g %d %d %d\n" % tuple(row) for row in block[list(POINT_DTYPE.names)])
            yield "".join(lines)

    return StreamingResponse(export(), media_type="text/plain",
                             headers={"Content-Disposition": f'attachment; filename="{path.stem}.xyz"'})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Diagnóstico do ambiente Docker.")
    parser.add_argument("--check-system", action="store_true", required=True)
    parser.parse_args()
    details = system()
    print(json.dumps(details, indent=2, ensure_ascii=False), flush=True)
    if not details["writable"]:
        sys.exit("O diretório /output não permite escrita.")
    sys.exit(subprocess.run([sys.executable, "/app/main.py", "--check-tools"], check=False).returncode)
