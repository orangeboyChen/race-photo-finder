"""Offline photo analysis and explicit model setup."""

import hashlib
import json
import os
import select
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import cv2
from PIL import Image, ImageOps

SOURCE = Path(__file__).resolve().parent
MODELS_URL = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"
MODELS = {
    "face_detection_yunet/face_detection_yunet_2023mar.onnx": (
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
    ),
    "face_recognition_sface/face_recognition_sface_2021dec.onnx": (
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
    ),
}


def model_paths(state, install=False):
    directory = state / "models"
    directory.mkdir(mode=0o700, exist_ok=True)
    paths = []
    for model, checksum in MODELS.items():
        path = directory / Path(model).name
        try:
            with path.open("rb") as handle:
                valid = hashlib.file_digest(handle, "sha256").hexdigest() == checksum
        except FileNotFoundError:
            valid = False
        if not valid:
            if not install:
                raise ValueError(
                    "Set up the offline models with uv run finder.py --install-models."
                )
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temporary:
                staged = Path(temporary.name)
                try:
                    with urllib.request.urlopen(f"{MODELS_URL}/{model}", timeout=60) as response:
                        shutil.copyfileobj(response, temporary)
                    temporary.flush()
                    with staged.open("rb") as handle:
                        if hashlib.file_digest(handle, "sha256").hexdigest() != checksum:
                            raise ValueError(f"Model checksum failed: {path.name}")
                    staged.replace(path)
                finally:
                    staged.unlink(missing_ok=True)
        paths.append(str(path))
    return paths


class VisionOCR:
    def __init__(self, state):
        self.process = None
        self.helper = state / "vision-ocr"
        source = SOURCE / "VisionOCR.swift"
        if not self.helper.is_file() or self.helper.stat().st_mtime_ns < source.stat().st_mtime_ns:
            executable = state / "vision-ocr.new"
            subprocess.run(
                ["xcrun", "swiftc", "-O", str(source), "-o", str(executable)],
                check=True,
                timeout=180,
            )
            executable.replace(self.helper)

    def close(self):
        process, self.process = self.process, None
        if process:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()

    def bib(self, path, bib):
        if self.process is None:
            self.process = subprocess.Popen(
                [self.helper, "ocr"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        try:
            self.process.stdin.write(json.dumps({"path": str(path), "bib": bib}).encode() + b"\n")
            self.process.stdin.flush()
            deadline = time.monotonic() + 40
            response = bytearray()
            while not response.endswith(b"\n"):
                ready, _, _ = select.select(
                    [self.process.stdout], [], [], max(deadline - time.monotonic(), 0)
                )
                if not ready:
                    raise TimeoutError("Apple Vision did not respond.")
                chunk = os.read(self.process.stdout.fileno(), 16384)
                if not chunk or len(response) > 1_000_000:
                    raise RuntimeError("Apple Vision returned an incomplete result.")
                response.extend(chunk)
            result = json.loads(response)
        except (OSError, ValueError, RuntimeError):
            self.close()
            raise
        if "error" in result:
            raise RuntimeError(f"Apple Vision error: {result['error']}")
        return result["hits"]

    def choose(self):
        output = subprocess.run(
            [self.helper, "choose"], capture_output=True, check=True, timeout=180
        )
        return json.loads(output.stdout)


class Analyzer:
    def __init__(self, state):
        detector, recognizer = model_paths(state)
        self.detector = cv2.FaceDetectorYN.create(detector, "", (320, 320), 0.85)
        self.recognizer = cv2.FaceRecognizerSF.create(recognizer, "")
        self.vision = VisionOCR(state)
        cv2.setNumThreads(2)

    def bib(self, path, bib):
        return self.vision.bib(path, bib)

    def preview(self, original, target):
        # All recognition and overlay positions share the same upright pixels.
        with Image.open(original, formats=["JPEG", "PNG", "WEBP"]) as image:
            image.draft("RGB", (3200, 3200))
            upright = ImageOps.exif_transpose(image)
            upright.thumbnail((3200, 3200), Image.Resampling.LANCZOS)
            temporary = target.with_suffix(".tmp")
            try:
                upright.convert("RGB").save(temporary, "JPEG", quality=89)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)

    def faces(self, path):
        pixels = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if pixels is None:
            raise ValueError("Preview is unavailable.")
        height, width = pixels.shape[:2]
        scale = min(1, 1920 / max(width, height))
        if scale < 1:
            pixels = cv2.resize(
                pixels,
                (max(1, round(width * scale)), max(1, round(height * scale))),
                interpolation=cv2.INTER_AREA,
            )
            height, width = pixels.shape[:2]
        self.detector.setInputSize((width, height))
        _, faces = self.detector.detect(pixels)
        result = []
        if faces is not None:
            for face in sorted(faces, key=lambda row: (float(row[0]), float(row[1]))):
                x, y, w, h = map(float, face[:4])
                left, top = max(0, x), max(0, y)
                right, bottom = min(width, x + w), min(height, y + h)
                if right <= left or bottom <= top:
                    continue
                aligned = self.recognizer.alignCrop(pixels, face)
                feature = self.recognizer.feature(aligned).reshape(-1)
                result.append(
                    {
                        "box": [
                            left / width,
                            top / height,
                            (right - left) / width,
                            (bottom - top) / height,
                        ],
                        "vector": feature.tolist(),
                    }
                )
        return result

    def best(self, path, reference):
        import numpy as np

        vector = np.array(reference, dtype=np.float32).reshape(1, -1)
        candidates = []
        for face in self.faces(path):
            candidate = np.array(face["vector"], dtype=np.float32).reshape(1, -1)
            cosine = self.recognizer.match(vector, candidate, cv2.FaceRecognizerSF_FR_COSINE)
            candidates.append((max(-1.0, min(1.0, cosine)), face["box"]))
        return max(candidates, key=lambda pair: pair[0], default=(None, None))


def fingerprint(metadata):
    return ":".join(
        str(field)
        for field in (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        )
    )


def open_original(root, relative, signature):
    """Open only the indexed regular file, without traversing symlinks."""
    import stat

    parts = Path(relative).parts
    if not parts or any(part in {"/", ".", ".."} for part in parts):
        raise ValueError("Invalid photo path.")
    directories = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    parent = os.open("/", directories)
    try:
        for part in (*Path(root).parts[1:], *parts[:-1]):
            directory = os.open(part, directories, dir_fd=parent)
            os.close(parent)
            parent = directory
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    handle = os.fdopen(descriptor, "rb")
    metadata = os.fstat(handle.fileno())
    if not stat.S_ISREG(metadata.st_mode) or fingerprint(metadata) != signature:
        handle.close()
        raise OSError("Original moved or changed.")
    return handle
