"""Storage primitive — persistent searchable storage."""

from __future__ import annotations

import importlib
import logging

# Always-available backend
import ultron.tools.storage.sqlite  # noqa: F401
from ultron.tools.storage._stubs import MemoryBackend, RetrievalResult
from ultron.tools.storage.chunking import Chunk, ChunkConfig, chunk_text
from ultron.tools.storage.context import ContextConfig, inject_context
from ultron.tools.storage.ingest import ingest_path, read_document

logger = logging.getLogger(__name__)

# Optional backends — imported lazily via ensure_backends(). Some (colbert,
# faiss, dense) pull torch/numpy, which must NOT load just because the CLI is
# imported (see tests/cli/test_cli.py::TestStartupResilience). Call sites that
# actually use a backend call ensure_backends() first.
_OPTIONAL_STORAGE_BACKENDS = (
    "bm25",
    "faiss_backend",
    "colbert_backend",
    "hybrid",
    "dense",
)

_backends_loaded = False


def ensure_backends() -> None:
    """Import optional storage backends so they register themselves.

    Idempotent and lazy: the torch/numpy-heavy backends load here, on first
    real use, rather than at package (and therefore CLI) import time.
    """
    global _backends_loaded
    if _backends_loaded:
        return
    _backends_loaded = True
    for _backend in _OPTIONAL_STORAGE_BACKENDS:
        try:
            importlib.import_module(f"ultron.tools.storage.{_backend}")
        except ImportError as _exc:
            logger.debug("Optional storage backend %s not loaded: %s", _backend, _exc)


__all__ = [
    "Chunk",
    "ChunkConfig",
    "ContextConfig",
    "MemoryBackend",
    "RetrievalResult",
    "chunk_text",
    "inject_context",
    "ingest_path",
    "read_document",
]
