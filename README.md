# make-prae web

A Vue 3/Vite frontend and separate FastAPI backend for the existing `make-prae` Python package. Profile data stays in the browser; saving profiles between visits is opt-in and uses local browser storage. Generated files and submitted TOML are processed in temporary server directories and are not retained. The API accepts completed profile and monthly TOML plus a `YYYY-MM` month field, then calls the package's public `read_profile`, `read`, and `generate` APIs.

## Local development

Install the existing make-prae package from its source checkout, plus system LibreOffice Calc and compatible UNO bindings. On Debian/Ubuntu, the same Python environment must see distro UNO bindings:

```sh
sudo apt install libreoffice-calc python3-uno python3-venv
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ../make-prae
.venv/bin/pip install -r backend/requirements.txt pytest httpx
cd frontend && npm install && npm run dev
```

Run the backend separately with `.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8000`. Configure Vite's `/api` proxy to `http://127.0.0.1:8000` during development (see `frontend/vite.config.js`). Keep development bound to loopback; do not expose it to the internet.

## Docker Compose deployment

Docker Compose builds a frontend image with Nginx and an API image with Debian's Python/UNO bindings and headless LibreOffice. It also needs the sibling `make-prae` source checkout used by local development. The default path is `../make-prae`; set `MAKE_PRAE_SOURCE` if it is elsewhere. The API is reachable only on the private Compose network. By default, the web port binds to `127.0.0.1:8080` on the host:

```sh
docker compose up --build -d
docker compose logs -f
```

Open `http://127.0.0.1:8080`. To use another local port, set `WEB_PORT`, for example `WEB_PORT=8090 docker compose up --build -d`. Stop the application with `docker compose down`. There is no generated-file volume: the API removes temporary workspaces when each request completes, and opt-in profiles remain in each user's browser.

The API container runs one Uvicorn worker, has a 180 second generation deadline, and uses temporary storage for LibreOffice. The web gateway caps request bodies at 256 KiB, limits validation and generation requests, and allows 200 seconds for document generation. The app is private by default. For LAN or internet access, keep the Compose port on loopback and place a trusted HTTPS reverse proxy in front. Configure that proxy with TLS, a request body limit, a per-client-IP rate limit, and a bounded upstream timeout. If the gateway is behind a reverse proxy, configure Nginx real-IP handling in `deploy/docker-nginx.conf` using only the actual proxy's trusted address so per-IP limits see the client address. Do not publish port 8000 or expose the Compose port directly to the internet.

The spreadsheet templates' redistribution rights are unresolved; keep this service private and do not publish images or make it publicly reachable until those rights are confirmed.

## API

OpenAPI is available at `/api/openapi.json`, Swagger UI at `/api/docs`.

- `GET /api/v1/health` returns only `{"status":"ok"}`.
- `POST /api/v1/validate` accepts JSON `{ "profile_toml": "...", "monthly_toml": "...", "month": "YYYY-MM" }` and returns `{ok, errors}`. Invalid input returns 422 with safe field-level errors.
- `POST /api/v1/generate` accepts the same fields and explicit booleans `include_ods` and `include_pdf`; default is both ODS forms. It returns a ZIP with generated files and `Content-Disposition`. `Cache-Control: no-store` is applied.

The body cap defaults to 256 KiB. Generation has a single in-process slot and starts one isolated Linux child process at a time, with a 180 second response timeout that kills its process group (including LibreOffice) if it expires. A concurrent request receives 503; anonymous validation/generation is limited to 8 requests per client socket per minute (429). Configure the reverse proxy to enforce a request body limit and rate limit too. Forwarded client IP headers are ignored by the app; only add proxy IP handling alongside an explicitly configured trusted proxy chain. Run exactly one Uvicorn worker until LibreOffice UNO is isolated from fixed port 2002. Generation errors and tracebacks are not returned to clients. Invalid body size returns 413, malformed request metadata returns 400, invalid fields return 422, and saturated or timed out generation returns 503.

The API writes profile and month files into a unique temporary directory, derives the month filename itself, validates with `read_profile` and `read`, then starts one isolated Linux child that calls the package `generate` API and builds the ZIP. The parent owns and cleans the temporary directory after success, failure, cancellation, or timeout; timeout kills the child process group, including LibreOffice. PDF-only still invokes the generator's PDF export (which creates ODS as an intermediate) and places only PDFs in the returned ZIP. The generator's LibreOffice launcher has its own startup/termination safeguards; keep the API timeout above its normal job duration.

## Linux home-lab deployment

Docker Compose is the easiest deployment option when Docker Engine is available. For a direct system-service deployment instead, install `libreoffice-calc`, `python3-uno`, and a compatible Python version on Debian/Ubuntu. Use a venv created with `--system-site-packages`, install the local make-prae source and this backend's requirements, and run a single process under an unprivileged service account. Example command:

```sh
.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8000 --workers 1
```

Expose only through a reverse proxy with HTTPS. Configure the proxy with a 256 KiB request body cap, a per-IP generation rate limit (start at 8/minute), and a bounded upstream timeout. Restrict network access to the proxy and keep the service private during development. Do not set wildcard CORS; same-origin hosting needs no CORS. If later hosted on a separate frontend origin, configure the exact HTTPS origin only. Operational logs should include request route, status, duration, and a random request ID only; do not log bodies, IP histories, profile fields, filenames supplied by clients, or generated content. Retain minimal access logs only as long as needed for operations and configure proxy logs the same way.

A sample reverse-proxy and systemd configuration is in `deploy/`. TLS certificates, hostname, trusted proxy addresses, service user, and firewall rules must be set for the actual home lab.

## Rights and release gate

The spreadsheet templates are based on Sport Austria forms. Template redistribution rights are unresolved. **Do not publish this package or make the service publicly reachable until those rights are confirmed.** This task does not publish a package, create release tags, or deploy the service.
