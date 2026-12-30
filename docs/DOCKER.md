# QuantDesk in Docker

One image runs QuantDesk on a Windows desktop, a Mac, and a cloud Linux VPS. Packaging lives in `Dockerfile`, Compose files, launch scripts, and this document. The vectorbt sweep path in `quantdesk/backtest/vector_sweep.py` now follows the NumPy next-bar fill rules so both backends agree.

If you only want to click icons and use the app, start with [QUICKSTART_BEGINNER.md](QUICKSTART_BEGINNER.md). This page is for people who are comfortable with Docker.

The container listens on port **8501**. Desktop Compose publishes that port on **127.0.0.1 only**. The cloud stack puts Caddy in front with HTTPS and HTTP basic authentication. The app can hold broker tokens: **never publish port 8501 on a public interface, and never run the cloud stack without auth**.

## Beginner desktop install

Windows: double-click `Install-QuantDesk.bat`.  
Mac: double-click `Install-QuantDesk.command`.

Those helpers install Docker Desktop if needed, download the published image, and create desktop icons. They do **not** build the image on the user's machine. Details: [QUICKSTART_BEGINNER.md](QUICKSTART_BEGINNER.md).

## Published image

GitHub Actions builds `ghcr.io/gauravrakhecha/quantdesk` for `linux/amd64` and `linux/arm64` and tags `latest` plus the version in `pyproject.toml`.

The first publish needs the repository owner to set the GHCR package visibility to **public** (GitHub → Packages → quantdesk → Package settings). Until that is done, pulls fail unless the user runs `docker login ghcr.io`.

Compose files pull that image by default. To build locally:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

## What the image contains

- Python 3.12 slim (`pyproject.toml` requires `>=3.11`)
- Dependencies pinned in [`docker/requirements.lock`](../docker/requirements.lock), generated from [`requirements.txt`](../requirements.txt) plus **Flask**, **PyPortfolioOpt**, and **vectorbt**
- **vectorbt 1.2.3**, so QuantDesk vector sweeps use `vectorbt.Portfolio.from_signals` instead of the NumPy fallback. `pandas-ta` still pins `numba==0.61.2`, while vectorbt 1.2.3 needs `numba>=0.66`, so the image installs the complete lock with `pip install --no-deps`
- Vendored OpenAlgo Charts under `quantdesk/viz/assets/openalgo-charts/dist/` (including `openalgo-charts.standalone.js`)
- A non-root user `quantdesk` (uid **10001**)
- `HEALTHCHECK` against `http://127.0.0.1:8501/_stcore/health`

On the verification host, `docker image inspect --format '{{.Size}}'` reported **834381384 bytes** (0.83 GB decimal / 0.78 GiB) for the linux/amd64 image. The `docker images` SIZE column on the same host reported **3.1 GB**. Those two numbers differ because Docker 29 with the containerd snapshotter reports a compressed/content size in `inspect` and a larger unpacked size in `docker images`. Quote the measurement method when comparing sizes.

`.dockerignore` drops `.git`, virtualenvs, caches, `.env*`, logs, `/data/`, `/datalake/`, `*.db`, `progress.json`, `plots/`, `/build/`, and tests. It does **not** drop every `dist/` folder, because the chart bundle lives in `quantdesk/viz/assets/openalgo-charts/dist/`.

## Persistence (one volume)

Updating or recreating the container must not wipe research data. Compose mounts a named volume `quantdesk-userdata` at `/app/userdata`.

`quantdesk/config.py` already honours three environment variables. The image sets them to paths inside that volume:

| What | App default | Container path |
|---|---|---|
| SQLite DB (`quantdesk_data.db`, WAL files) | `MODULAR_DB_FILE` | `/app/userdata/quantdesk_data.db` |
| Parquet / CSV downloads | `QUANTDESK_DATA_DIR` | `/app/userdata/data` |
| Data lake + Research Lab DuckDB | `QUANTDESK_DATALAKE_DIR` | `/app/userdata/datalake` |

These paths are still hard-coded under the app root. The entrypoint creates each folder (or file) on the volume and symlinks the app-root name to it:

| App path | Why it is written |
|---|---|
| `strategies/` | Saved Strategy Builder JSON |
| `indicator_presets/` | Saved indicator presets |
| `pine_scripts/` | User Pine scripts |
| `plots/` | Plot save directory |
| `.workflow/` | `quantdesk.log`, error reports, live-runner pid/log, `live_events.jsonl` |
| `.master_cache/` | Cached Upstox / OpenAlgo master contract |
| `.env` | Written by sidebar **Save to .env** (`save_local_dotenv`) |
| `data/`, `datalake/` | Also linked so a Settings path of `/app/data` still lands on the volume |
| `quantdesk_data.db` | Linked for any caller that still opens the default filename; the process itself uses `MODULAR_DB_FILE` so WAL files stay on the volume |

On first start, if `strategies/`, `indicator_presets/`, or `pine_scripts/` on the volume are empty, the entrypoint seeds the built-in starter strategies, two indicator presets, and the generic Pine examples. Existing files are left alone.

`docker compose down` and `docker compose up -d --build` keep the named volume. **`docker compose down -v` deletes it.** Back up before that.

**Linux bind mount ownership.** If you replace the named volume with a host folder, that folder **must be owned by uid 10001** (the non-root `quantdesk` user). A directory owned by your login user will make the container fail to write the database, `.env`, and data lake:

```bash
mkdir -p userdata
sudo chown -R 10001:10001 userdata
```

```yaml
volumes:
  - ./userdata:/app/userdata
```

The optional OpenAlgo sidecar under `services/openalgo` is **not** persisted by this Compose stack. That folder is outside `/app/userdata`. Run OpenAlgo on the host, or mount `services/` yourself if you add a sidecar later.

**Saved broker keys.** Sidebar **Save to .env** writes `/app/userdata/.env`. Compose `env_file` is optional (`required: false`). Do **not** put blank `UPSTOX_API_KEY=` lines in the host `.env`: Compose injects those empty strings, and the app will not override an existing variable, so the saved keys silently stop loading after a restart.

## Desktop setup (Windows)

Beginners should use `Install-QuantDesk.bat`. After that, the desktop **QuantDesk** icon starts the app.

Technical users:

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it.
2. Optional: copy [`.env.example`](../.env.example) to `.env` only if you need host-level overrides. Leave Upstox and OpenAlgo secret lines commented unless you are setting a real value. Blank `KEY=` lines override keys saved later with **Save to .env**. Compose loads `.env` when the file exists and ignores a missing file.
3. `docker compose pull && docker compose up -d`

The beginner installer stores data in `%USERPROFILE%\QuantDesk\data` and writes `%USERPROFILE%\QuantDesk\compose.env`. The default Compose file still uses the named volume `quantdesk-userdata` when `QUANTDESK_HOST_DATA` is unset.

Other Windows helpers (existing `install.bat` / `run.bat` are unchanged):

- `QuantDesk-Update.bat` — pull the newest image and recreate the container; keeps data
- `QuantDesk-Stop.bat` — stop the container; keeps data
- `Backup-QuantDesk.bat` / `Restore-QuantDesk.bat` — dated zip in Documents

macOS / Linux:

```bash
chmod +x quantdesk.sh
./quantdesk.sh          # pull if needed, start
./quantdesk.sh update   # pull newest image, keep data
./quantdesk.sh stop
```

Manual equivalent:

```bash
docker compose pull
docker compose up -d
# browser: http://localhost:8501
```

The UI is bound to localhost. Other machines on the LAN cannot open it.

### OpenAlgo on the desktop

QuantDesk talks to OpenAlgo over HTTP. Inside the container, `http://127.0.0.1:5000` is the container itself, not OpenAlgo on the host.

1. Run OpenAlgo Desktop or OpenAlgo Web on the host (default port 5000).
2. In the QuantDesk sidebar, set the OpenAlgo host to `http://host.docker.internal:5000`.
3. Desktop Compose already adds `extra_hosts: host.docker.internal:host-gateway` so the same hostname works on Linux Docker Engine.

This packaging does not start OpenAlgo and does not place orders.

## Cloud setup (Linux VPS, including Hostinger)

Use a VPS with a public IPv4 address and a DNS name you control. QuantDesk stays on the internal Compose network. Only Caddy publishes 80 and 443.

### 1. Install Docker

On Ubuntu (Hostinger VPS or similar):

```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker "$USER"
# log out and back in so the docker group applies
```

Official Docker Engine packages are also fine. Confirm with `docker compose version`.

### 2. DNS

Create an **A** record for your hostname (for example `quantdesk.example.com`) pointing at the VPS public IPv4 address. Wait until it resolves. Caddy needs ports 80 and 443 reachable from the internet to issue a Let's Encrypt certificate.

If you use Hostinger DNS, add the A record in hPanel. Do not change MX or other mail records.

### 3. Clone and configure

```bash
git clone https://github.com/gauravrakhecha/historytester.git
cd historytester
cp .env.example .env
```

Edit `.env`:

- `QD_DOMAIN` — the hostname only, no `https://`
- `QD_BASIC_AUTH_USER` — login name
- `QD_BASIC_AUTH_HASH` — bcrypt hash (see below)
- Optional Upstox key and secret: uncomment those lines and fill real values. Do not leave `UPSTOX_API_KEY=` blank.

Desktop Compose does not set `UPSTOX_REDIRECT_URI`, so a value saved in the volume `.env` or the app default `http://localhost:8501` applies. Cloud Compose sets `UPSTOX_REDIRECT_URI=https://${QD_DOMAIN}`.

Generate the bcrypt hash (Caddy `basic_auth` expects bcrypt):

```bash
docker run --rm caddy:2.10-alpine caddy hash-password --plaintext 'choose-a-long-password'
```

Paste the full hash into `.env`. If the hash contains `$`, wrap the value in **single quotes**:

```bash
QD_BASIC_AUTH_HASH='$2a$14$.............................................'
```

Cloud Compose sets `UPSTOX_REDIRECT_URI=https://${QD_DOMAIN}` automatically.

### 4. Start

```bash
docker compose -f docker-compose.cloud.yml pull
docker compose -f docker-compose.cloud.yml up -d
docker compose -f docker-compose.cloud.yml config   # optional: print the resolved file
```

Someone technical should do this cloud setup once. Beginners should use the desktop installer instead.

Open `https://YOUR_DOMAIN`. The browser asks for the basic-auth user and password **before** Streamlit loads. A request with no credentials must receive **401**.

Caddy obtains and renews the certificate. Streamlit websockets are proxied by `reverse_proxy` with no extra upgrade flags.

Validate without starting:

```bash
QD_DOMAIN=quantdesk.example.com \
QD_BASIC_AUTH_USER=quantdesk \
QD_BASIC_AUTH_HASH='$2a$14$example' \
docker compose -f docker-compose.cloud.yml config
```

### 5. Upstox redirect URI

In the [Upstox developer console](https://account.upstox.com/developer/apps), set the app redirect URI to exactly:

```text
https://YOUR_DOMAIN
```

That must match `UPSTOX_REDIRECT_URI`. A leftover `http://localhost:8501` value will fail the OAuth callback on the VPS.

### 6. OpenAlgo on a VPS

If OpenAlgo runs on the **same VPS host** (not in this Compose file), set the QuantDesk OpenAlgo host to `http://host.docker.internal:5000`. Cloud Compose adds `host.docker.internal:host-gateway`.

If OpenAlgo listens only on `127.0.0.1` on the host, the container still cannot reach it through the published host port unless OpenAlgo binds a reachable address or you add a host firewall rule you understand. Prefer OpenAlgo on the host gateway, and do not publish OpenAlgo to the public internet without its own authentication.

This stack does not enable live trading automation. The `services/openalgo` sidecar tree is not stored on the QuantDesk userdata volume.

## Authentication and security

- Desktop: port 8501 is published on `127.0.0.1` only. Anyone who can use that Windows or Linux login can open the UI.
- Cloud: Caddy **basic_auth is mandatory**. The Streamlit port is not published. Do not add `ports: ["8501:8501"]` to the cloud file.
- Do not commit `.env`, `*.db`, `userdata/`, or private Pine scripts.
- Broker tokens can live in the SQLite settings DB and in `.env` on the volume. Treat volume backups as secrets.
- AGPL: if you run a modified QuantDesk as a network service for other users, offer the corresponding source.

## Backups

Named volume:

```bash
docker run --rm \
  -v quantdesk-userdata:/data \
  -v "$PWD":/backup \
  alpine tar czf /backup/quantdesk-userdata-$(date +%Y%m%d).tgz -C /data .
```

The Compose project prefix can change the volume name. List volumes with `docker volume ls` and use the name that ends in `quantdesk-userdata`.

Restore into a stopped stack:

```bash
docker compose stop
docker run --rm \
  -v quantdesk-userdata:/data \
  -v "$PWD":/backup \
  alpine sh -c "rm -rf /data/* /data/.[!.]* && tar xzf /backup/quantdesk-userdata-YYYYMMDD.tgz -C /data"
docker compose start
```

Also export settings JSON from the Settings page if you want a secrets-free copy of research defaults.

## Updating

Desktop: `QuantDesk-Update.bat`, the Mac **Update QuantDesk** icon, or `./quantdesk.sh update`.

Cloud:

```bash
git pull
docker compose -f docker-compose.cloud.yml pull
docker compose -f docker-compose.cloud.yml up -d
```

Rebuilds replace the image and container. The `quantdesk-userdata` volume stays. Confirm the UI still shows your strategies and data lake after the update.

## Health checks

```bash
curl -fsS http://127.0.0.1:8501/_stcore/health
curl -fsS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8501/
docker inspect --format '{{.State.Health.Status}}' quantdesk
```

Cloud (after auth):

```bash
curl -fsS -u "$QD_BASIC_AUTH_USER:YOUR_PASSWORD" https://YOUR_DOMAIN/_stcore/health
curl -sS -o /dev/null -w "%{http_code}\n" https://YOUR_DOMAIN/
# expect 401 without -u
```
