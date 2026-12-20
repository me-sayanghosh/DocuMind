import { DurableObject } from "cloudflare:workers";

const API_PORT = 8000;
const HEALTH_PATH = "/api/v1/healthz";
// Startup runs migrations and imports the RAG stack, so allow it time.
const STARTUP_DEADLINE_MS = 120_000;
// Uploaded PDFs are processed inside the API process after the upload request
// returns, so keep an idle container alive long enough for that to finish.
const INACTIVITY_TIMEOUT_MS = 30 * 60 * 1000;

// One instance: migrations run on container start, and without Redis the rate
// limits and daily quota are counted in process memory.
const API_INSTANCE_NAME = "api-0";

const CONTAINER_ENTRYPOINT = [
	"sh",
	"-c",
	"alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 " +
		`--port ${API_PORT} --proxy-headers --forwarded-allow-ips='*'`,
];

// Worker vars and secrets that the backend reads from its environment.
const PASSTHROUGH_ENV = [
	"LLM_PROVIDER",
	"LLM_MODEL",
	"LLM_FAST_MODEL",
	"EMBED_PROVIDER",
	"STORAGE_BACKEND",
	"S3_BUCKET",
	"S3_REGION",
	"DATABASE_URL",
	"JWT_SECRET",
	"S3_ENDPOINT_URL",
	"S3_ACCESS_KEY_ID",
	"S3_SECRET_ACCESS_KEY",
	// Optional:
	"GEMINI_API_KEY",
	"ANTHROPIC_API_KEY",
	"REDIS_URL",
	"RESEND_API_KEY",
	"FRONTEND_URL",
] as const;

const INSTANCE_TYPES = [
	"lite",
	"basic",
	"standard-1",
	"standard-2",
	"standard-3",
	"standard-4",
] as const;
type InstanceType = (typeof INSTANCE_TYPES)[number];

function instanceType(value: string): InstanceType {
	const match = INSTANCE_TYPES.find((type) => type === value);
	if (!match) {
		throw new Error(`CONTAINER_INSTANCE must be one of ${INSTANCE_TYPES.join(", ")}`);
	}
	return match;
}

function containerEnv(env: Env, origin: string): Record<string, string> {
	// Optional secrets are not declared in the config, so read whatever is set.
	const source = new Map<string, unknown>(Object.entries(env));
	const out: Record<string, string> = {
		ENVIRONMENT: "production",
		LOG_LEVEL: "INFO",
		// No Redis unless configured: ingestion and quotas then run in process.
		REDIS_URL: "",
	};
	for (const key of PASSTHROUGH_ENV) {
		const value = source.get(key);
		if (typeof value === "string" && value !== "") {
			out[key] = value;
		}
	}
	// The frontend and API share one origin; default links and CORS to it.
	out.FRONTEND_URL ??= origin;
	out.CORS_ORIGINS = out.FRONTEND_URL;
	return out;
}

export class Api extends DurableObject<Env> {
	private starting: Promise<void> | undefined;

	private get container(): Container {
		const { container } = this.ctx;
		if (!container) {
			throw new Error("This Durable Object has no container configured");
		}
		return container;
	}

	async fetch(request: Request): Promise<Response> {
		try {
			this.starting ??= this.startAndWaitForHealth(new URL(request.url).origin).finally(() => {
				this.starting = undefined;
			});
			await this.starting;
		} catch (error) {
			console.error("API container failed to start", error);
			return Response.json(
				{
					error: {
						code: "SERVICE_UNAVAILABLE",
						message: "The API is starting or unavailable. Try again shortly.",
					},
				},
				{ status: 503, headers: { "Retry-After": "10" } },
			);
		}

		const url = new URL(request.url);
		const forwarded = new Request(`http://container${url.pathname}${url.search}`, request);
		forwarded.headers.delete("host");
		// The container is reachable only through this Worker, so it can trust these
		// headers; overwrite any client-supplied values so the IP can't be spoofed.
		forwarded.headers.set("X-Forwarded-For", request.headers.get("CF-Connecting-IP") ?? "");
		forwarded.headers.set("X-Forwarded-Proto", url.protocol.replace(":", ""));
		forwarded.headers.set("X-Forwarded-Host", url.host);
		return this.container.getTcpPort(API_PORT).fetch(forwarded);
	}

	private async startAndWaitForHealth(origin: string): Promise<void> {
		const { container } = this;
		if (!container.running) {
			container.start({
				image: container.images.base,
				instance: instanceType(this.env.CONTAINER_INSTANCE),
				entrypoint: CONTAINER_ENTRYPOINT,
				// Postgres, R2's S3 API and the LLM provider are on the internet.
				enableInternet: true,
				env: containerEnv(this.env, origin),
			});
		}
		await container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS);

		const port = container.getTcpPort(API_PORT);
		const deadline = Date.now() + STARTUP_DEADLINE_MS;
		let lastError: unknown;
		while (Date.now() < deadline) {
			try {
				const response = await port.fetch(`http://container${HEALTH_PATH}`, {
					signal: AbortSignal.timeout(2000),
				});
				await response.body?.cancel();
				if (response.ok) {
					return;
				}
				lastError = new Error(`Health check returned ${response.status}`);
			} catch (error) {
				lastError = error;
			}
			await scheduler.wait(500);
		}
		throw new Error("API container did not become healthy", { cause: lastError });
	}
}

const API_HEADERS: Record<string, string> = {
	"X-Content-Type-Options": "nosniff",
	"Referrer-Policy": "same-origin",
	"X-Frame-Options": "DENY",
};

export default {
	async fetch(request, env, ctx): Promise<Response> {
		const { pathname } = new URL(request.url);
		if (pathname === "/api" || pathname.startsWith("/api/")) {
			const upstream = await ctx.exports.Api.getByName(API_INSTANCE_NAME).fetch(request);
			const response = new Response(upstream.body, upstream);
			for (const [name, value] of Object.entries(API_HEADERS)) {
				response.headers.set(name, value);
			}
			return response;
		}
		return env.ASSETS.fetch(request);
	},
} satisfies ExportedHandler<Env>;
