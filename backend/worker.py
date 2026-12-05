"""One-shot generation child; parent owns and removes the supplied temp workspace."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .app import GeneratePayload, _build_zip


def failure_code(error: BaseException) -> str:
    detail = str(error).casefold()
    if isinstance(error, TimeoutError) or any(
        marker in detail for marker in ("libreoffice", "uno", "connection refused")
    ):
        return "RUNTIME_UNAVAILABLE"
    return "GENERATION_FAILED"


def main() -> None:
    try:
        workspace = Path(sys.argv[1])
        payload = GeneratePayload.model_validate_json(sys.stdin.buffer.read())
        sys.stdout.buffer.write(_build_zip(payload, workspace))
        sys.stdout.buffer.flush()
    except BaseException as error:
        # Send only a fixed diagnostic category; never log inputs or a traceback.
        print(failure_code(error), file=sys.stderr, flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
