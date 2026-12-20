import { bindings, defineConfig, defineContainer, exports } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

// The FastAPI backend, built from the same Dockerfile as the other deploys.
const api = defineContainer({
	name: "docchat-api",
	schedulingPolicy: "durable-object",
	images: {
		base: {
			dockerfile: "../backend/Dockerfile",
			buildContext: "../backend",
		},
	},
	observability: { enabled: true },
});

// `cf dev` runs in development mode: local disk storage and the fake LLM, so it needs
// no R2 or LLM keys. Builds and deploys run in production mode.
export default defineConfig(({ mode }) => {
	const dev = mode === "development";
	return {
		worker: {
			name: "docchat",
			compatibilityDate: "2026-12-20",
			entrypoint,
			observability: {
				enabled: true,
				logs: { enabled: true },
			},
			// The React build (../frontend/dist, see vite.config.ts) is served as static
			// assets; only /api goes through the Worker to the container.
			assets: {
				notFoundHandling: "single-page-application",
				runWorkerFirst: ["/api", "/api/*"],
			},
			env: {
				ASSETS: bindings.assets(),

				// Container sizing. "basic" (1 GiB) fits the default hash embedder;
				// use "standard-1" (4 GiB) or larger with EMBED_PROVIDER=sentence_transformers.
				CONTAINER_INSTANCE: bindings.text("basic"),

				// Non-secret backend settings, passed to the container as env vars.
				LLM_PROVIDER: bindings.text(dev ? "fake" : "gemini"),
				LLM_MODEL: bindings.text("gemini-2.5-flash"),
				LLM_FAST_MODEL: bindings.text("gemini-2.5-flash"),
				EMBED_PROVIDER: bindings.text("hash"),
				STORAGE_BACKEND: bindings.text(dev ? "local" : "s3"),
				S3_BUCKET: bindings.text("docchat-uploads"),
				S3_REGION: bindings.text("auto"),

				// Required secrets (set in .dev.vars.production, uploaded on deploy).
				DATABASE_URL: bindings.secret(),
				JWT_SECRET: bindings.secret(),
				S3_ENDPOINT_URL: bindings.secret(),
				S3_ACCESS_KEY_ID: bindings.secret(),
				S3_SECRET_ACCESS_KEY: bindings.secret(),
				// Optional secrets are read when present: GEMINI_API_KEY, ANTHROPIC_API_KEY,
				// REDIS_URL, RESEND_API_KEY, FRONTEND_URL.

				// Declaring the bucket lets `cf deploy` create it. The backend reaches it
				// through R2's S3 API with the keys above, not through this binding.
				UPLOADS: bindings.r2({ name: "docchat-uploads" }),
			},
			exports: {
				Api: exports.durableObject({
					storage: "sqlite",
					container: api,
				}),
			},
		},
		containers: [api],
	};
});
