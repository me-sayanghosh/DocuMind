import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

// Runs on the Workers free plan: the Worker serves the React build and forwards
// /api to the FastAPI backend hosted elsewhere (deploy/render-free.yaml).
export default defineConfig({
	worker: {
		name: "docchat",
		compatibilityDate: "2026-12-20",
		entrypoint,
		observability: {
			enabled: true,
			logs: { enabled: true },
		},
		// The React build (../frontend/dist, see vite.config.ts) is served as static
		// assets; only /api goes through the Worker to the backend.
		assets: {
			notFoundHandling: "single-page-application",
			runWorkerFirst: ["/api", "/api/*"],
		},
		env: {
			ASSETS: bindings.assets(),
			// Set in .dev.vars (local) or .dev.vars.production (uploaded on deploy).
			// The backend's public base URL, e.g. https://docchat-api.onrender.com
			BACKEND_URL: bindings.secret(),
			// Must equal the backend's ORIGIN_SECRET, so only this Worker can reach it.
			ORIGIN_SECRET: bindings.secret(),
		},
	},
});
