"""Optional, offline CPU embeddings. Importing this module needs only the stdlib."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import http.client
import ipaddress
import json
import math
from numbers import Real
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit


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

    def __init__(
        self, model_dir: str | os.PathLike[str], *, threads: int | None = None
    ):
        if threads is not None and (type(threads) is not int or not 1 <= threads <= 64):
            raise SemanticError("threads must be an integer from 1 through 64")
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
        opts.intra_op_num_threads = (
            threads if threads is not None else min(4, os.cpu_count() or 1)
        )
        opts.inter_op_num_threads = 1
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


_SINGLE_LABEL_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_SURROGATES = re.compile(r"[\ud800-\udfff]")


class OpenAICompatibleEncoder:
    """Stdlib-only client for a local OpenAI-compatible /v1/embeddings endpoint (Ollama, vLLM, etc.)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        allow_private_host: bool = False,
        timeout: float = 120.0,
    ):
        if not isinstance(base_url, str) or not base_url.strip():
            raise SemanticError("embedding base_url must be a nonblank string")
        if (
            not isinstance(model, str)
            or not model.strip()
            or len(model) > 256
            or "\x00" in model
        ):
            raise SemanticError("a valid embedding model name is required")
        if (
            not isinstance(timeout, Real)
            or type(timeout) is bool
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise SemanticError("timeout must be a positive finite number")
        try:
            parsed = urlsplit(base_url)
            port = parsed.port
        except ValueError:
            raise SemanticError("invalid embedding endpoint URL") from None
        if (
            parsed.scheme != "http"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not parsed.hostname
        ):
            raise SemanticError("embedding endpoint must be a plain http:// URL")
        clean_path = parsed.path.rstrip("/")
        if clean_path not in ("/v1", "/v1/embeddings"):
            raise SemanticError(
                "embedding endpoint path must be /v1 or /v1/embeddings"
            )
        host = parsed.hostname
        is_loopback = host in ("127.0.0.1", "::1", "localhost")
        if not is_loopback:
            if not allow_private_host:
                raise SemanticError(
                    "embedding endpoint must be local loopback (or private/container host with explicit opt-in)"
                )
            try:
                addr = ipaddress.ip_address(host)
            except ValueError:
                if not _SINGLE_LABEL_HOST.fullmatch(host):
                    raise SemanticError(
                        "embedding endpoint host must be loopback, private IP, or single-label container name"
                    ) from None
            else:
                if (
                    not (addr.is_private or addr.is_loopback)
                    or addr.is_link_local
                    or addr.is_unspecified
                    or addr.is_multicast
                ):
                    raise SemanticError(
                        "embedding endpoint IP must be loopback or private"
                    )
        self._host = host
        self._port = port if port is not None else 80
        self._path = "/v1/embeddings"
        self._model = model
        self._timeout = float(timeout)
        profile = {"model": model, "protocol": "openai-embeddings/v1"}
        encoded = json.dumps(profile, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
        self._identity = "dw-oai-embed:" + hashlib.sha256(encoded).hexdigest()

    @property
    def identity(self) -> str:
        return self._identity

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise TypeError("expected a list of strings")
        if not texts:
            return []
        for text in texts:
            if len(text) > MAX_TEXT_CHARS:
                raise SemanticError(
                    f"text exceeds the {MAX_TEXT_CHARS}-character limit; split it before encoding"
                )
            if "\x00" in text or _SURROGATES.search(text):
                raise SemanticError("could not encode the supplied text as Unicode")
        payload = json.dumps(
            {"model": self._model, "input": texts},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        conn = http.client.HTTPConnection(
            self._host, self._port, timeout=self._timeout
        )
        try:
            conn.request(
                "POST",
                self._path,
                body=payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            response = conn.getresponse()
            raw = response.read((64 << 20) + 1)
            if response.status != 200 or len(raw) > (64 << 20):
                raise SemanticError("local embedding endpoint request failed")
        except SemanticError:
            raise
        except (OSError, http.client.HTTPException):
            raise SemanticError("local embedding endpoint unavailable") from None
        finally:
            conn.close()
        try:
            doc = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise SemanticError("invalid embedding endpoint response") from None
        if not isinstance(doc, dict):
            raise SemanticError("invalid embedding endpoint response")
        data = doc.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise SemanticError("unexpected embedding response length")
        ordered: list[list[float] | None] = [None] * len(texts)
        for item in data:
            if not isinstance(item, dict):
                raise SemanticError("invalid embedding response item")
            idx = item.get("index")
            vec = item.get("embedding")
            if (
                type(idx) is not int
                or not 0 <= idx < len(texts)
                or ordered[idx] is not None
            ):
                raise SemanticError("invalid embedding response index")
            if not isinstance(vec, list) or not vec:
                raise SemanticError("invalid embedding vector")
            if any(
                type(x) is bool or not isinstance(x, Real) or not math.isfinite(x)
                for x in vec
            ):
                raise SemanticError("invalid embedding coordinates")
            ordered[idx] = [float(x) for x in vec]
        return [vec for vec in ordered if vec is not None]
