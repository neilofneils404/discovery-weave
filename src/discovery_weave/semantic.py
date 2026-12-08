"""Optional, offline CPU embeddings. Importing this module needs only the stdlib."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat


class SemanticError(ValueError):
    """Fixed diagnostic: never include a passage, query, tokenizer input or URL."""


@dataclass(frozen=True)
class Asset:
    name: str
    upstream: str
    size: int
    sha256: str

    def check(self, data: bytes) -> None:
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.sha256:
            raise SemanticError(f"size or SHA-256 mismatch for pinned {self.name}")


REPO = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "321b1453a093b6ed637ddb765600dbdd288610c8"
TOKENIZER = "tokenizer.json"
GRAPH = "model_quint8_avx2.onnx"
ASSETS = (
    Asset(
        TOKENIZER,
        TOKENIZER,
        466247,
        "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
    ),
    Asset(
        GRAPH,
        "onnx/" + GRAPH,
        23046789,
        "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21",
    ),
)
DIMENSIONS = 384
CLS, SEP = 101, 102
WINDOW, OVERLAP = 256, 32  # WINDOW includes the two framing tokens.
MAX_TEXT_CHARS = 131072  # Refuse, never truncate, before allocating tokenizer output.


@contextmanager
def _model_directory(path: str | os.PathLike[str]):
    path = Path(path).absolute()
    try:
        if (
            not path.name
            or path.name == ".."
            or path.parent.resolve(strict=True) != path.parent
        ):
            raise SemanticError(
                "choose a model directory under a real, non-symlink parent"
            )
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise SemanticError(
            "a real local model directory is required; use scripts/fetch_model.py"
        ) from None
    try:
        yield fd
    finally:
        os.close(fd)


def _read_assets(fd: int) -> dict[str, bytes]:
    """Return exactly the verified bytes that the native parsers will consume."""
    if set(os.listdir(fd)) != {a.name for a in ASSETS}:
        raise SemanticError(
            "model directory must contain exactly the two pinned assets"
        )
    files = {}
    for asset in ASSETS:
        try:
            # NONBLOCK avoids hanging on a FIFO substituted for an asset.
            name_fd = os.open(
                asset.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
            )
        except OSError:
            raise SemanticError(
                f"unreadable or linked model asset: {asset.name}"
            ) from None
        try:
            info = os.fstat(name_fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != asset.size
            ):
                raise SemanticError(
                    f"expected a single-link regular file of the pinned size: {asset.name}"
                )
            with os.fdopen(name_fd, "rb", closefd=False) as stream:
                data = stream.read(asset.size + 1)
        finally:
            os.close(name_fd)
        asset.check(data)
        files[asset.name] = data
    return files


def _windows(pieces: list[int]):
    """Yield framed windows and the slice with new, unpadded positions to pool."""
    start = 0
    while True:
        end = min(start + WINDOW - 2, len(pieces))
        ids = [CLS, *pieces[start:end], SEP]
        last = end == len(pieces)
        yield ids, slice(0 if not start else OVERLAP + 1, len(ids) if last else -1)
        if last:
            return
        start = end - OVERLAP


def _identity(versions: tuple[str, str, str]) -> str:
    # Bump the policy revision for any behavioral change not described by dimensions/pins.
    profile = {
        "model": [REPO, REVISION, [(a.upstream, a.sha256) for a in ASSETS]],
        "policy": "wordpiece/no-pad/single-window-batch/first-context-mean-f64/l2/v1",
        "window": [WINDOW, OVERLAP, CLS, SEP],
        "dimensions": DIMENSIONS,
        "input_char_limit": MAX_TEXT_CHARS,
        "provider": "CPUExecutionProvider",
        "versions_numpy_onnxruntime_tokenizers": versions,
    }
    encoded = json.dumps(profile, sort_keys=True, separators=(",", ":")).encode("ascii")
    return "dw-minilm-l6-v2:" + hashlib.sha256(encoded).hexdigest()


class LocalEncoder:
    """Encode in caller order with one CPU session; never discover or fetch a model."""

    def __init__(self, model_dir: str | os.PathLike[str]):
        with _model_directory(model_dir) as directory:
            files = _read_assets(directory)
        try:
            import numpy as np
            import onnxruntime as ort
            import tokenizers
        except ImportError:
            raise ImportError(
                "install the optional semantic dependencies; see docs/semantic.md"
            ) from None

        ort.disable_telemetry_events()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.enable_profiling = False
        opts.log_severity_level = 4
        self._session = ort.InferenceSession(
            files[GRAPH], sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._session.disable_fallback()
        if (
            self._session.get_providers() != ["CPUExecutionProvider"]
            or {v.name for v in self._session.get_inputs()}
            != {"input_ids", "attention_mask", "token_type_ids"}
            or "last_hidden_state" not in {v.name for v in self._session.get_outputs()}
        ):
            raise SemanticError("unexpected CPU graph interface")
        self._tokenizer = tokenizers.Tokenizer.from_buffer(files[TOKENIZER])
        self._tokenizer.no_truncation()  # The pinned JSON otherwise truncates at 128.
        self._tokenizer.no_padding()
        if [self._tokenizer.token_to_id(x) for x in ("[CLS]", "[SEP]")] != [CLS, SEP]:
            raise SemanticError("unexpected tokenizer framing")
        self._np = np
        self._identity = _identity(
            (np.__version__, ort.__version__, tokenizers.__version__)
        )

    @property
    def identity(self) -> str:
        return self._identity

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise TypeError("expected a list of strings")
        if any(len(t) > MAX_TEXT_CHARS for t in texts):
            raise SemanticError(
                f"text exceeds the {MAX_TEXT_CHARS}-character limit; split it before encoding"
            )
        return [self._encode_one(text) for text in texts]

    def _encode_one(self, text: str) -> list[float]:
        try:
            pieces = self._tokenizer.encode(text, add_special_tokens=False).ids
        except Exception:
            # Native text conversion errors may otherwise echo user input.
            raise SemanticError(
                "could not tokenize the supplied text as Unicode"
            ) from None
        np = self._np
        total = np.zeros(DIMENSIONS, dtype=np.float64)
        for ids, keep in _windows(pieces):
            tokens = np.asarray([ids], dtype=np.int64)
            inputs = {
                "input_ids": tokens,
                "attention_mask": np.ones_like(tokens),
                "token_type_ids": np.zeros_like(tokens),
            }
            try:
                (hidden,) = self._session.run(["last_hidden_state"], inputs)
            except Exception:
                raise SemanticError("local CPU encoding failed") from None
            if not isinstance(hidden, np.ndarray) or hidden.shape != (
                1,
                len(ids),
                DIMENSIONS,
            ):
                raise SemanticError("unexpected token embedding shape")
            total += hidden[0, keep].sum(axis=0, dtype=np.float64)
        mean = total / (len(pieces) + 2)
        norm = float(np.linalg.norm(mean))
        if not np.isfinite(norm) or norm == 0:
            raise SemanticError("invalid local embedding norm")
        return (mean / norm).tolist()
