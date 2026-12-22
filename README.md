# S3 browser

A read-only local web app for browsing any S3-compatible object store: AWS S3,
Cloudflare R2, MinIO, SeaweedFS and others.

## Run

With [uv](https://docs.astral.sh/uv/):

```sh
uv run s3-browser    # --port 9000 to use another port
```

Or with Docker:

```sh
docker compose up --build -d
```

Open http://127.0.0.1:8090 and add a connection.

In Docker, `localhost` is the container itself. To reach a store running on
your machine, use `http://host.docker.internal:<port>` as the endpoint URL.

## Connections

Add, edit, delete and switch connections in the sidebar.

| Setting | Notes |
| --- | --- |
| Endpoint URL | Leave empty for AWS S3 |
| Region | `us-east-1` suits most local stores; use `auto` for Cloudflare R2 |
| Path-style URLs | Needed for SeaweedFS and MinIO |

If the credentials cannot list buckets, open one directly by adding
`&bucket=my-bucket` to the address after selecting the connection.

Connections, including secret keys, are stored unencrypted in
`~/.config/s3-browser/connections.json` (or under `$XDG_CONFIG_HOME`), readable
only by you. Docker keeps its own copy in the `config` volume, which
`docker compose down -v` deletes. Secret keys are never sent to the browser.

The app has no login, so keep it on 127.0.0.1.

## Test

```sh
uv run pytest
```

The tests use moto, so they need no running object store.
