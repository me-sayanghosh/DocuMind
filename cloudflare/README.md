# Deploying DocuMind on Cloudflare

One Worker serves the whole app:

- **Frontend:** the React build (`../frontend/dist`) is served as static assets, with SPA routing and the same security headers as `frontend/nginx.conf`.
- **API:** requests to `/api/*` go through the Worker to the FastAPI backend, which runs in a [Container](https://developers.cloudflare.com/containers/) built from `../backend/Dockerfile`. The container starts on the first request, runs `alembic upgrade head`, and stops after 30 minutes without traffic.
- **Uploads:** stored in the R2 bucket `docchat-uploads` through R2's S3 API.
- **Postgres:** not on Cloudflare. Use a hosted Postgres with pgvector, such as Neon or Supabase.
- **Redis:** optional. Without it, uploaded PDFs are processed inside the API container, and rate limits and the daily quota are counted in memory, so they reset when the container restarts.

## Prerequisites

- A Cloudflare account on the Workers Paid plan ($5/month). Containers are billed on it, beyond its included usage.
- Docker with `buildx`, running locally: `cf deploy` builds the image (`linux/amd64`).
- Node.js 22.19+ or 24.11+.

## One-time setup

1. Install and sign in:

   ```sh
   cd cloudflare
   npm install
   npx cf auth login
   ```

2. Create a Postgres database with the `vector` extension available. Hosted providers let the database owner run `CREATE EXTENSION vector`, which the first migration does.

3. Create an R2 API token: in the Cloudflare dashboard, go to **R2 → Manage API tokens** and create a token with **Object Read & Write**, scoped to the `docchat-uploads` bucket. You need its Access Key ID, its Secret Access Key, and your account ID for the endpoint. The first `cf deploy` creates the bucket if it doesn't exist yet. You can also create it first with `npx cf r2 buckets create --name docchat-uploads`.

4. Create the secrets file:

   ```sh
   cp .dev.vars.example .dev.vars.production
   ```

   Fill in `DATABASE_URL`, `JWT_SECRET`, the three `S3_*` values and `GEMINI_API_KEY`. `.dev.vars*` files are gitignored.

## Deploy

```sh
npm run deploy
```

This builds the frontend, builds and pushes the API image, uploads the Worker, and sets the secrets from `.dev.vars.production`. The app is then served at `https://docchat.<your-subdomain>.workers.dev`. The first API request after an idle period waits a few seconds for the container to start.

To use your own domain, add it under `worker.domains` in `cloudflare.config.ts`, or in the dashboard. Set `FRONTEND_URL` in the secrets file if emails should link somewhere other than the address the app is opened at.

## Configuration

Non-secret settings are plain vars in `cloudflare.config.ts`:

- `CONTAINER_INSTANCE` defaults to `basic` (1/4 vCPU, 1 GiB). With `EMBED_PROVIDER=sentence_transformers`, use `standard-1` (4 GiB) or larger.
- `LLM_PROVIDER` defaults to `gemini`. For Anthropic, set it to `anthropic`, set the model names, and put `ANTHROPIC_API_KEY` in the secrets file.

Changing a var or secret takes effect the next time the container starts. Redeploying restarts it.

The app runs as a single API container. Migrations run on container start, and without Redis the rate limits live in that one process. Before running more than one instance, add Redis (`REDIS_URL`) and move migrations out of container startup.

## Local development

```sh
npm run dev
```

This runs the Worker and the API container locally with Docker. In development mode the backend uses local disk storage and the fake LLM, so it only needs `DATABASE_URL` and `JWT_SECRET` in `.dev.vars`. The container reaches a Postgres on your machine at `host.docker.internal`, for example `postgresql://postgres:pw@host.docker.internal:5432/docchat`.

## Logs

Worker and container logs are in the dashboard under **Workers & Pages → docchat → Logs**. For a live stream, run `npx cf observability tail`.
