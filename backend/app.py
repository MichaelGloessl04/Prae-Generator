"""Stateless REST API for the make-prae package."""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import signal
import sys
import tempfile
import time
import zipfile
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from make_prae import generate, read, read_profile

MAX_BODY = int(os.getenv("MAX_REQUEST_BYTES", str(256 * 1024)))
GENERATION_TIMEOUT = int(os.getenv("GENERATION_TIMEOUT_SECONDS", "180"))
RATE_WINDOW = 60
RATE_LIMIT = int(os.getenv("RATE_LIMIT_PER_MINUTE", "8"))

app = FastAPI(title="make-prae API", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
_jobs = asyncio.Semaphore(1)
_hits: dict[str, deque[float]] = defaultdict(deque)
_last_rate_prune = 0.0


class Payload(BaseModel):
    profile_toml: Annotated[str, Field(min_length=1)]
    monthly_toml: Annotated[str, Field(min_length=1)]
    month: Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


class GeneratePayload(Payload):
    include_ods: bool = True
    include_pdf: bool = False


def _error(status: int, code: str, message: str, field: str | None = None):
    body = {"ok": False, "errors": [{"code": code, "message": message, "field": field}]}
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


class RequestLimitMiddleware:
    """Bound the full ASGI request body, including chunked requests."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        length = headers.get(b"content-length")
        if length:
            try:
                if int(length) > MAX_BODY:
                    return await self._reject(send, 413, "request_too_large", "Die Anfrage überschreitet die zulässige Größe.")
            except ValueError:
                return await self._reject(send, 400, "invalid_content_length", "Ungültige Content-Length-Angabe.")
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY:
                return await self._reject(send, 413, "request_too_large", "Die Anfrage überschreitet die zulässige Größe.")
            chunks.append(chunk)
            more = message.get("more_body", False)
        sent = False
        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            # Keep the real ASGI receive channel for response streaming. Returning
            # an immediate disconnect here makes StreamingResponse cancel its body.
            return await receive()
        async def add_no_store(message):
            if message["type"] == "http.response.start" and scope.get("path") in {"/api/v1/generate", "/api/v1/validate"}:
                message["headers"][:] = [(key, value) for key, value in message["headers"] if key.lower() != b"cache-control"]
                message["headers"].append((b"cache-control", b"no-store"))
            await send(message)
        await self.app(scope, replay, add_no_store)

    async def _reject(self, send, status, code, message):
        import json
        body = json.dumps({"ok": False, "errors": [{"code": code, "message": message, "field": None}]}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(RequestLimitMiddleware)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Never echo Pydantic's input payload: it may contain private profile TOML.
    fields = sorted({str(err.get("loc", [""])[-1]) for err in exc.errors()})
    allowed = {"profile_toml", "monthly_toml", "month", "include_ods", "include_pdf"}
    safe_fields = [field for field in fields if field in allowed]
    errors = [{"code": "invalid_request", "field": field, "message": "Prüfe die Anfragefelder und Pflichtangaben."} for field in safe_fields]
    if not errors:
        errors = [{"code": "invalid_request", "field": None, "message": "Prüfe das Anfrageformat und die Pflichtangaben."}]
    return JSONResponse({"ok": False, "errors": errors}, status_code=422, headers={"Cache-Control": "no-store"})


@app.get("/api/v1/health")
async def health():
    return {"status": "ok"}


def _check_rate(request: Request):
    # Forwarded headers are intentionally ignored. Configure the reverse proxy to
    # rate-limit requests; the application uses the socket peer as a short-lived key.
    address = request.client.host if request.client else "unknown"
    global _last_rate_prune
    now = time.monotonic()
    if now - _last_rate_prune > RATE_WINDOW:
        for key, times in list(_hits.items()):
            if not times or now - times[-1] > RATE_WINDOW:
                _hits.pop(key, None)
        _last_rate_prune = now
    if len(_hits) > 4096:
        stale = [key for key, times in _hits.items() if not times or now - times[-1] > RATE_WINDOW]
        for key in stale:
            _hits.pop(key, None)
        while len(_hits) > 4096:
            _hits.pop(next(iter(_hits)))
    bucket = _hits[address]
    while bucket and now - bucket[0] > RATE_WINDOW:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT:
        return _error(429, "rate_limited", "Zu viele Anfragen. Bitte warte eine Minute und versuche es erneut.")
    bucket.append(now)
    return None


def _parse(profile_text: str, month_text: str, month: str, root: Path):
    profile_path = root / "profile.toml"
    profile_path.write_text(profile_text, encoding="utf-8")
    profile = read_profile(profile_path)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Der Monat muss das Format JJJJ-MM haben.")
    month_path = root / f"{month}.toml"
    month_path.write_text(month_text, encoding="utf-8")
    document = read(str(month_path), profile)
    return profile, document, month_path


def _field_for(error: str):
    text = error.lower()
    if "profile" in text or "social insurance" in text or "checkbox" in text:
        return "profile_toml"
    return "monthly_toml"


@app.post("/api/v1/validate")
async def validate(payload: Payload, request: Request):
    limited = _check_rate(request)
    if limited:
        return limited
    try:
        with tempfile.TemporaryDirectory(prefix="make-prae-validate-") as temp:
            _parse(payload.profile_toml, payload.monthly_toml, payload.month, Path(temp))
        return {"ok": True, "errors": []}
    except Exception as exc:
        message = "Prüfe die Profilangaben und die TOML-Syntax." if _field_for(str(exc)) == "profile_toml" else "Prüfe die Monats-TOML auf Syntax und Pflichtangaben."
        return JSONResponse({"ok": False, "errors": [{"code": "invalid_input", "field": _field_for(str(exc)), "message": message}]}, status_code=422, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/generate")
async def create(payload: GeneratePayload, request: Request):
    limited = _check_rate(request)
    if limited:
        return limited
    if not payload.include_ods and not payload.include_pdf:
        return _error(422, "output_required", "Wähle ODS, PDF oder beide Formate aus.")
    if _jobs.locked():
        return _error(503, "busy", "Ein Dokument wird gerade erstellt. Bitte versuche es gleich erneut.")
    await _jobs.acquire()
    acquired = True
    try:
        with tempfile.TemporaryDirectory(prefix="make-prae-job-") as temp:
            root = Path(temp)
            _parse(payload.profile_toml, payload.monthly_toml, payload.month, root)
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "backend.worker", str(root),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                cwd=Path(__file__).resolve().parents[1],
            )
            try:
                archive, diagnostic = await asyncio.wait_for(
                    process.communicate(payload.model_dump_json().encode("utf-8")),
                    timeout=GENERATION_TIMEOUT,
                )
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
                return _error(503, "generation_timeout", "Die Erstellung hat zu lange gedauert. LibreOffice wurde beendet. Bitte versuche es erneut.")
            except asyncio.CancelledError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
                raise
            if process.returncode != 0 or not archive:
                if diagnostic.strip() == b"RUNTIME_UNAVAILABLE":
                    return _error(503, "generation_runtime_unavailable", "Die Dokumenterstellung benötigt eine funktionierende LibreOffice-Installation mit passenden Python-UNO-Bindings auf dem Server.")
                return _error(503, "generation_failed", "Die Dokumenterstellung ist auf dem Server fehlgeschlagen. Prüfe die LibreOffice/UNO-Installation und die Serverkonfiguration.")
            month = payload.month
            return Response(content=archive, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="Prae_{month}.zip"', "Cache-Control": "no-store"})
    except Exception as exc:
        message = str(exc)
        if isinstance(exc, ValueError):
            return JSONResponse({"ok": False, "errors": [{"code": "invalid_input", "field": _field_for(message), "message": "Prüfe die Profilangaben und die TOML-Syntax." if _field_for(message) == "profile_toml" else "Prüfe die Monats-TOML auf Syntax und Pflichtangaben."}]}, status_code=422, headers={"Cache-Control": "no-store"})
        return _error(503, "generation_failed", "Die Dokumenterstellung ist auf dem Server fehlgeschlagen. Prüfe die LibreOffice/UNO-Installation und die Serverkonfiguration.")
    finally:
        if acquired:
            _jobs.release()


def _build_zip(payload: GeneratePayload, root: Path) -> bytes:
    _, document, _ = _parse(payload.profile_toml, payload.monthly_toml, payload.month, root)
    month = document.date.strftime("%Y-%m")
    # make-prae derives its internal ODS basenames from the destination directory.
    output = root / f"Prae_{month}"
    generate(document, output, export_pdf=payload.include_pdf)
    files = []
    for form in (1, 2):
        if payload.include_ods:
            files.append(output / f"Prae_{month}_{form}.ods")
        if payload.include_pdf:
            files.append(output / f"Prae_{month}_{form}.pdf")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, arcname=path.name)
    return stream.getvalue()


def _generate_zip(payload: GeneratePayload):
    with tempfile.TemporaryDirectory(prefix="make-prae-job-") as temp:
        content = _build_zip(payload, Path(temp))
        month = payload.month
        return Response(content=content, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="Prae_{month}.zip"', "Cache-Control": "no-store"})
