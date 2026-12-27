import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np


LOG = logging.getLogger("fotogrametria")
MODEL_FILES = ("cameras.bin", "images.bin", "points3D.bin")
MIN_FRAMES = 6


class PipelineError(Exception):
    pass


# A verificação e a execução usam a mesma lista de opções.
def commands(args, job):
    frames = job / "01-frames"
    features = job / "02-sift" / "database.db"
    matches = job / "03-matches" / "database.db"
    sparse = job / "04-sparse"
    undistorted = job / "05-undistorted"
    scene = job / "06-scene"
    dense = job / "07-dense"
    sift_matching = {
        "SiftMatching.use_gpu": 0,
        "SiftMatching.num_threads": args.threads,
        "SiftMatching.max_num_matches": args.features,
    }
    return {
        "sift": (("colmap", "feature_extractor"), {
            "database_path": features,
            "image_path": frames,
            "ImageReader.single_camera": 1,
            "ImageReader.camera_model": args.camera_model,
            "SiftExtraction.use_gpu": 0,
            "SiftExtraction.num_threads": args.threads,
            "SiftExtraction.max_image_size": args.max_size,
            "SiftExtraction.max_num_features": args.features,
        }),
        "sequential": (("colmap", "sequential_matcher"), {
            "database_path": matches,
            **sift_matching,
            "SequentialMatching.overlap": args.overlap,
            "SequentialMatching.quadratic_overlap": 0,
            "SequentialMatching.loop_detection": 0,
        }),
        "exhaustive": (("colmap", "exhaustive_matcher"), {
            "database_path": matches,
            **sift_matching,
            "ExhaustiveMatching.block_size": 24,
        }),
        "mapper": (("colmap", "mapper"), {
            "database_path": matches,
            "image_path": frames,
            "output_path": sparse,
            "Mapper.num_threads": args.threads,
            "Mapper.min_model_size": args.min_registered,
            "Mapper.max_num_models": 5,
        }),
        "undistort": (("colmap", "image_undistorter"), {
            "image_path": frames,
            "input_path": sparse / "selected",
            "output_path": undistorted,
            "output_type": "COLMAP",
            "max_image_size": args.max_size,
        }),
        "convert": (("InterfaceCOLMAP",), {
            "input-file": undistorted,
            "output-file": scene / "scene.mvs",
            "working-folder": scene,
            "image-folder": undistorted / "images",
            "max-threads": args.threads,
        }),
        "dense": (("DensifyPointCloud",), {
            "input-file": dense / "scene.mvs",
            "output-file": dense / "dense.mvs",
            "working-folder": dense,
            # O arquivo interno permite exportar PLY sem listas de visibilidade.
            "archive-type": 2,
            "max-threads": args.threads,
            "resolution-level": args.dense_level,
            "max-resolution": args.dense_size,
            "min-resolution": min(320, args.dense_size),
            "number-views": args.dense_views,
            "number-views-fuse": args.fuse_views,
            "geometric-iters": args.geometric_iters,
            "estimate-colors": 2,
            "estimate-normals": 0,
            "remove-dmaps": 1,
        }),
    }


def check_tools(specs):
    with tempfile.TemporaryDirectory() as directory:
        version = subprocess.check_output(
            ["colmap", "help"], cwd=directory, stderr=subprocess.STDOUT, text=True
        )
        if not re.search(r"COLMAP 3\.8\b", version):
            raise PipelineError("COLMAP 3.8 esperado. Reconstrua a imagem Docker.")
        for tool, options in specs.values():
            result = subprocess.run(
                [*tool, "--help"], cwd=directory, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=30, check=False,
            )
            # OpenMVS 2.3.0 pode retornar código diferente de zero ao exibir ajuda.
            advertised = set(re.findall(r"--([\w.-]+)", result.stdout))
            missing = sorted(options.keys() - advertised)
            if missing:
                raise PipelineError(f"{shlex.join(tool)} sem opções esperadas: {', '.join(missing)}")
            if tool == ("DensifyPointCloud",) and "cuda-device" in advertised:
                raise PipelineError("OpenMVS foi compilado com CUDA. Reconstrua a imagem Docker.")
        LOG.info("CLI verificada para COLMAP 3.8 e OpenMVS CPU. OpenCV %s.", cv2.__version__)


def run_command(spec, directory, logfile):
    tool, options = spec
    command = list(tool)
    for name, value in options.items():
        command.extend((f"--{name}", str(value)))
    LOG.info("%s", shlex.join(command))
    with logfile.open("wb") as log:
        log.write((shlex.join(command) + "\n").encode())
        with subprocess.Popen(
            command, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True,
        ) as process:
            try:
                while chunk := process.stdout.read1(65536):
                    log.write(chunk)
                    log.flush()
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                status = process.wait()
            except BaseException:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                raise
    if status:
        hint = " Possível encerramento por falta de memória." if status == -signal.SIGKILL else ""
        raise PipelineError(f"{shlex.join(tool)} falhou (código {status}).{hint} Consulte {logfile}.")


def extract_frames(video, directory, args):
    capture = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
    try:
        if not capture.isOpened():
            raise PipelineError("OpenCV não conseguiu abrir o MP4.")
        source_fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(source_fps) or source_fps <= 0:
            raise PipelineError("O vídeo não fornece uma taxa nominal válida.")
        reported_count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        total = int(reported_count) if math.isfinite(reported_count) and reported_count > 0 else 0
        step = max(1.0, source_fps / args.fps)
        if total > 1 and args.max_frames > 1:
            step = max(step, (total - 1) / (args.max_frames - 1))
        LOG.info("Vídeo a %.2f fps. Amostragem prevista de %.2f fps.", source_fps, source_fps / step)
        index = 0
        candidates = 0
        accepted = 0
        blurred = 0
        duplicates = 0
        previous = None
        while candidates < args.max_frames and capture.grab():
            if index >= round(candidates * step):
                ok, frame = capture.retrieve()
                if not ok or frame is None:
                    raise PipelineError(f"Falha ao decodificar o quadro {index}.")
                candidates += 1
                height, width = frame.shape[:2]
                scale = min(1, args.max_size / max(height, width))
                if scale < 1:
                    frame = cv2.resize(
                        frame, (max(1, round(width * scale)), max(1, round(height * scale))),
                        interpolation=cv2.INTER_AREA,
                    )
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                sharpness = cv2.Laplacian(gray, cv2.CV_32F).var()
                thumbnail = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA)
                if sharpness < args.blur_threshold:
                    blurred += 1
                elif (args.duplicate_threshold > 0 and previous is not None
                      and cv2.mean(cv2.absdiff(thumbnail, previous))[0] <= args.duplicate_threshold):
                    duplicates += 1
                else:
                    destination = directory / f"frame_{index:09d}.jpg"
                    if not cv2.imwrite(str(destination), frame, [cv2.IMWRITE_JPEG_QUALITY, 94]):
                        raise PipelineError(f"Não foi possível gravar {destination}.")
                    accepted += 1
                    previous = thumbnail
                if candidates % 20 == 0:
                    LOG.info("%d candidatos avaliados, %d quadros aceitos.", candidates, accepted)
            index += 1
        LOG.info("%d quadros aceitos de %d. Descartados %d por borrão e %d por similaridade.",
                 accepted, candidates, blurred, duplicates)
        if accepted < max(MIN_FRAMES, args.min_registered):
            raise PipelineError("Quadros úteis insuficientes. Ajuste --fps e os limiares dos filtros.")
    finally:
        capture.release()


def validate_images(directory, minimum, max_size, expected=None):
    images = sorted(directory.glob("*.jpg"))
    if len(images) < minimum or (expected is not None and len(images) != expected):
        raise PipelineError(f"Quantidade de JPEGs inválida em {directory}: {len(images)}.")
    for image in images:
        decoded = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
        if decoded is None or max(decoded.shape) > max_size:
            raise PipelineError(f"Imagem inválida ou maior que o limite: {image}.")
    return len(images)


def validate_db(path, expected, minimum, matched=False):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise PipelineError(f"Banco COLMAP inválido: {path}.")
        registered = {name for (name,) in db.execute("SELECT name FROM images")}
        if registered != expected:
            raise PipelineError("O banco COLMAP não contém a lista esperada de imagens.")
        usable, = db.execute("SELECT COUNT(*) FROM descriptors WHERE rows >= 15").fetchone()
        if usable < minimum:
            raise PipelineError("Poucas imagens com descritores SIFT suficientes para reconstrução.")
        if matched:
            pairs, = db.execute("SELECT COUNT(*) FROM two_view_geometries WHERE rows >= 15").fetchone()
            if pairs < minimum - 1:
                raise PipelineError("Poucos pares verificados. Tente --matcher exhaustive ou aumente a sobreposição.")
            LOG.info("%d pares com pelo menos 15 correspondências verificadas.", pairs)


def model_counts(directory):
    counts = []
    for name, min_record_size in zip(MODEL_FILES, (24, 73, 51)):
        path = directory / name
        with path.open("rb") as file:
            count, = struct.unpack("<Q", file.read(8))
        if count < 1 or path.stat().st_size < 8 + count * min_record_size:
            raise PipelineError(f"Modelo COLMAP vazio ou truncado em {path}.")
        counts.append(count)
    return counts[1], counts[2]


def require_scene(path, magic=b"MVSI"):
    with path.open("rb") as file:
        if file.read(4) != magic or path.stat().st_size <= 20:
            raise PipelineError(f"Cena OpenMVS inválida: {path}.")


def validate_ply(path):
    types = {"float": "f4", "float32": "f4", "uchar": "u1", "uint8": "u1"}
    with path.open("rb") as file:
        if file.readline(256).strip() != b"ply":
            raise PipelineError(f"Arquivo PLY inválido: {path}.")
        if file.readline(256).strip() != b"format binary_little_endian 1.0":
            raise PipelineError("Formato binário PLY inesperado.")
        count = 0
        fields = []
        for _ in range(64):
            words = file.readline(1024).decode("ascii").split()
            if words and words[0] == "comment":
                continue
            if len(words) == 3 and words[:2] == ["element", "vertex"] and count == 0:
                count = int(words[2])
            elif len(words) == 3 and words[0] == "property" and words[1] in types and count > 0:
                fields.append((words[2], "<" + types[words[1]]))
            elif words == ["end_header"]:
                break
            else:
                raise PipelineError("Cabeçalho PLY inesperado.")
        else:
            raise PipelineError("Cabeçalho PLY incompleto.")
        layout = np.dtype(fields)
        for name, kind in (("x", "f"), ("y", "f"), ("z", "f"), ("red", "u"), ("green", "u"), ("blue", "u")):
            if name not in layout.fields or layout[name].kind != kind:
                raise PipelineError(f"Campo PLY ausente ou inválido: {name}.")
        if count < 1 or path.stat().st_size != file.tell() + count * layout.itemsize:
            raise PipelineError("PLY vazio ou com tamanho incompatível com o cabeçalho.")
        for offset in range(0, count, 65536):
            points = np.fromfile(file, dtype=layout, count=min(65536, count - offset))
            if any(not np.isfinite(points[axis]).all() for axis in ("x", "y", "z")):
                raise PipelineError("PLY contém coordenadas não finitas.")
    return count


def pipeline(video, job, output, args, specs):
    frames = job / "01-frames"
    features = job / "02-sift"
    matches = job / "03-matches"
    sparse = job / "04-sparse"
    undistorted = job / "05-undistorted"
    scene = job / "06-scene"
    dense = job / "07-dense"
    stage_dirs = (frames, features, matches, sparse, undistorted, scene, dense)

    def command(name, directory):
        run_command(specs[name], directory, job / f"{name}.log")

    def db_check(directory, matched=False):
        names = {image.name for image in frames.glob("*.jpg")}
        validate_db(directory / "database.db", names, args.min_registered, matched)

    def match_images():
        # O matcher altera o banco. A cópia preserva o checkpoint do SIFT.
        source_uri = (features / "database.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source_uri, uri=True)) as source:
            with closing(sqlite3.connect(matches / "database.db")) as target:
                source.backup(target)
        matcher = args.matcher
        if matcher == "auto":
            matcher = "exhaustive" if len(list(frames.glob("*.jpg"))) <= 60 else "sequential"
        LOG.info("Modo de correspondência: %s.", matcher)
        command(matcher, matches)

    def reconstruct():
        command("mapper", sparse)
        models = []
        for directory in sorted(sparse.iterdir()):
            if directory.is_dir() and all((directory / name).is_file() for name in MODEL_FILES):
                images, points = model_counts(directory)
                models.append((images, points, directory))
        if not models or max(models)[0] < args.min_registered:
            raise PipelineError("O COLMAP registrou poucas câmeras. Verifique textura, paralaxe e sobreposição.")
        images, points, best = max(models)
        best.rename(sparse / "selected")
        LOG.info("Modelo %s selecionado com %d/%d câmeras e %d pontos esparsos.",
                 best.name, images, len(list(frames.glob("*.jpg"))), points)

    def check_sparse():
        images, _ = model_counts(sparse / "selected")
        if images < args.min_registered:
            raise PipelineError("Modelo esparso com câmeras insuficientes.")

    def check_undistorted():
        expected, _ = model_counts(sparse / "selected")
        actual, _ = model_counts(undistorted / "sparse")
        if actual != expected:
            raise PipelineError("A correção da distorção não preservou todas as câmeras do modelo.")
        validate_images(undistorted / "images", args.min_registered, args.max_size, expected)

    def densify():
        # Os caminhos na cena são relativos. Ambas as pastas têm o mesmo diretório pai.
        shutil.copyfile(scene / "scene.mvs", dense / "scene.mvs")
        command("dense", dense)

    def check_dense():
        require_scene(dense / "dense.mvs", b"MVS\0")
        return validate_ply(dense / "dense.ply")

    stages = (
        ("Extrair e filtrar imagens", lambda: extract_frames(video, frames, args),
         lambda: validate_images(frames, max(MIN_FRAMES, args.min_registered), args.max_size)),
        ("Extrair SIFT em CPU", lambda: command("sift", features), lambda: db_check(features)),
        ("Encontrar correspondências", match_images, lambda: db_check(matches, matched=True)),
        ("Reconstruir modelo esparso", reconstruct, check_sparse),
        ("Corrigir distorção das imagens", lambda: command("undistort", undistorted), check_undistorted),
        ("Converter modelo para OpenMVS", lambda: command("convert", scene),
         lambda: require_scene(scene / "scene.mvs")),
        ("Densificar e estimar cores", densify, check_dense),
    )

    rebuild = False
    result = None
    for index, (directory, stage) in enumerate(zip(stage_dirs, stages), start=1):
        description, execute, validate = stage
        marker = job / f".{directory.name}.complete"
        if not rebuild and marker.is_file():
            try:
                result = validate()
            except (PipelineError, OSError, ValueError, sqlite3.Error, struct.error) as error:
                LOG.warning("Checkpoint inválido em %s: %s", directory.name, error)
            else:
                LOG.info("[%d/%d] %s. Checkpoint recuperado.", index, len(stages), description)
                continue
        if not rebuild:
            # Invalida os checkpoints dependentes antes de refazer qualquer etapa.
            for dependent in stage_dirs[index - 1:]:
                (job / f".{dependent.name}.complete").unlink(missing_ok=True)
            rebuild = True
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir()
        started = time.monotonic()
        LOG.info("[%d/%d] %s.", index, len(stages), description)
        try:
            execute()
            result = validate()
            marker.touch()
        finally:
            LOG.info("[%d/%d] Tempo da etapa: %.1f s.", index, len(stages), time.monotonic() - started)

    final_path = output / f"{job.name}.ply"
    with tempfile.NamedTemporaryFile(dir=output, prefix=f".{job.name}-", suffix=".tmp", delete=False) as temp:
        temporary = Path(temp.name)
        try:
            with (dense / "dense.ply").open("rb") as source:
                shutil.copyfileobj(source, temp, length=1024 * 1024)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            temporary.chmod(0o644)
            temporary.replace(final_path)
        finally:
            temporary.unlink(missing_ok=True)
    LOG.info("Nuvem densa colorida: %s (%s vértices).", final_path, result)


def bounded(converter, lower, upper):
    def parse(value):
        number = converter(value)
        if not math.isfinite(number) or not lower <= number <= upper:
            raise argparse.ArgumentTypeError(f"Valor esperado entre {lower} e {upper}.")
        return number

    return parse


def parse_args():
    parser = argparse.ArgumentParser(
        description="Reconstrói uma nuvem 3D colorida a partir de um MP4 de uma órbita em torno de um objeto.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("video", nargs="?", type=Path, help="MP4 dentro de /input")
    parser.add_argument("--fps", type=bounded(float, 0.01, 120), default=2.0, help="taxa alvo de amostragem")
    parser.add_argument("--max-size", type=bounded(int, 320, 1280), default=1280, help="lado maior máximo dos JPEGs")
    parser.add_argument("--max-frames", type=bounded(int, MIN_FRAMES, 2000), default=160,
                        help="limite de candidatos, distribuídos pela duração do vídeo")
    parser.add_argument("--blur-threshold", type=bounded(float, 0, 1e6), default=20.0,
                        help="variância mínima do Laplaciano")
    parser.add_argument("--duplicate-threshold", type=bounded(float, 0, 255), default=1.0,
                        help="diferença média máxima entre miniaturas similares (0 desativa)")
    parser.add_argument("--threads", type=bounded(int, 1, 2), default=2, help="threads das ferramentas")
    parser.add_argument("--camera-model", choices=("SIMPLE_RADIAL", "RADIAL", "OPENCV", "PINHOLE"),
                        default="SIMPLE_RADIAL", help="modelo da câmera de entrada")
    parser.add_argument("--features", type=bounded(int, 256, 8192), default=4096, help="limite de descritores por imagem")
    parser.add_argument("--matcher", choices=("auto", "sequential", "exhaustive"), default="auto",
                        help="auto usa exaustivo com até 60 quadros aceitos e sequencial acima")
    parser.add_argument("--overlap", type=bounded(int, 2, 60), default=10, help="vizinhos no matcher sequencial")
    parser.add_argument("--min-registered", type=bounded(int, 3, 2000), default=5,
                        help="mínimo de câmeras registradas em um modelo")
    parser.add_argument("--dense-level", type=bounded(int, 0, 3), default=1, help="reduções por fator dois no OpenMVS")
    parser.add_argument("--dense-size", type=bounded(int, 320, 1280), default=640,
                        help="resolução máxima da etapa densa")
    parser.add_argument("--dense-views", type=bounded(int, 2, 12), default=4,
                        help="vistas vizinhas por mapa de profundidade")
    parser.add_argument("--fuse-views", type=bounded(int, 2, 12), default=2,
                        help="mínimo de vistas consistentes por ponto")
    parser.add_argument("--geometric-iters", type=bounded(int, 0, 4), default=1,
                        help="iterações de consistência geométrica")
    parser.add_argument("--work-dir", type=Path, default=Path("/output/work"), help="pasta de intermediários")
    parser.add_argument("--output-dir", type=Path, default=Path("/output"), help="pasta para o PLY final")
    parser.add_argument("--check-tools", action="store_true", help="verifica as opções disponíveis e sai")
    args = parser.parse_args()
    if not args.check_tools and args.video is None:
        parser.error("Informe o caminho do vídeo MP4.")
    if args.min_registered > args.max_frames:
        parser.error("--min-registered deve ser menor ou igual a --max-frames.")
    if args.fuse_views > min(args.dense_views + 1, args.min_registered):
        parser.error("--fuse-views excede o número de vistas disponíveis.")
    return args


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main():
    args = parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    started = time.monotonic()
    try:
        os.environ["OMP_NUM_THREADS"] = str(args.threads)
        os.environ["OMP_THREAD_LIMIT"] = str(args.threads)
        os.environ["OPENCV_FFMPEG_THREADS"] = str(args.threads)
        cv2.setNumThreads(args.threads)
        cv2.ocl.setUseOpenCL(False)
        if args.check_tools:
            check_tools(commands(args, Path("/tmp")))
            return 0
        video = args.video.absolute()
        if video.suffix.lower() != ".mp4" or not video.is_file():
            raise PipelineError(f"MP4 de entrada inexistente ou inválido: {video}.")
        with video.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256")
        config = {name: value for name, value in vars(args).items() if not isinstance(value, Path)}
        digest.update(Path(__file__).read_bytes())
        digest.update(json.dumps(config, sort_keys=True).encode())
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", video.stem)[:80] or "video"
        job = args.work_dir.resolve() / f"{stem}-{digest.hexdigest()[:16]}"
        output = args.output_dir.resolve()
        job.mkdir(parents=True, exist_ok=True)
        output.mkdir(parents=True, exist_ok=True)
        with (job / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise PipelineError(f"Este trabalho já está em execução: {job}.") from error
            handler = logging.FileHandler(job / "pipeline.log", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logging.getLogger().addHandler(handler)
            LOG.info("Entrada: %s. Intermediários: %s.", video, job)
            specs = commands(args, job)
            check_tools(specs)
            pipeline(video, job, output, args, specs)
        return 0
    except KeyboardInterrupt:
        LOG.warning("Execução interrompida. Repita o comando para retomar.")
        return 130
    except (PipelineError, OSError, ValueError, cv2.error, sqlite3.Error,
            struct.error, subprocess.SubprocessError) as error:
        LOG.error("%s", error)
        return 1
    finally:
        LOG.info("Tempo total desta execução: %.1f s.", time.monotonic() - started)


if __name__ == "__main__":
    sys.exit(main())
