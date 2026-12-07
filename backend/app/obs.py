"""Observability: structured JSON logs for every traced step; Langfuse spans when configured."""
from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager

log = logging.getLogger("procura.trace")
_lf = None
if os.environ.get("LANGFUSE_PUBLIC_KEY"):
    try:  # optional dependency
        from langfuse import Langfuse
        _lf = Langfuse()
    except Exception:  # pragma: no cover
        _lf = None


@contextmanager
def span(name: str, **attrs):
    t0 = time.perf_counter()
    err = None
    try:
        yield
    except Exception as e:
        err = type(e).__name__
        raise
    finally:
        ms = int((time.perf_counter() - t0) * 1000)
        log.info(json.dumps(dict(span=name, ms=ms, error=err, **{k: str(v)[:200] for k, v in attrs.items()})))
        if _lf is not None:  # pragma: no cover
            try:
                _lf.trace(name=name, metadata=dict(ms=ms, error=err, **{k: str(v)[:200] for k, v in attrs.items()}))
            except Exception:
                pass
