// Serves the frontend as static assets and forwards /api to the backend, so the
// browser sees one origin (no CORS, and the refresh-token cookie just works).

const API_HEADERS: Record<string, string> = {
	"X-Content-Type-Options": "nosniff",
	"Referrer-Policy": "same-origin",
	"X-Frame-Options": "DENY",
};

async function proxyToBackend(request: Request, env: Env): Promise<Response> {
	const url = new URL(request.url);
	const target = new URL(`${url.pathname}${url.search}`, env.BACKEND_URL);
	const forwarded = new Request(target, request);
	// The backend only serves requests carrying the shared secret, so it can trust
	// these headers; overwrite any client-supplied values so the IP can't be spoofed.
	forwarded.headers.set("X-Origin-Secret", env.ORIGIN_SECRET);
	forwarded.headers.set("X-Forwarded-For", request.headers.get("CF-Connecting-IP") ?? "");
	forwarded.headers.set("X-Forwarded-Proto", url.protocol.replace(":", ""));
	forwarded.headers.set("X-Forwarded-Host", url.host);

	let upstream: Response;
	try {
		upstream = await fetch(forwarded, { redirect: "manual" });
	} catch (error) {
		console.error("Backend unreachable", error);
		return Response.json(
			{
				type: "about:blank",
				title: "Service Unavailable",
				status: 503,
				detail: "The API is starting or unavailable. Try again shortly.",
				code: "SERVICE_UNAVAILABLE",
			},
			{ status: 503, headers: { "Retry-After": "10" } },
		);
	}

	const response = new Response(upstream.body, upstream);
	for (const [name, value] of Object.entries(API_HEADERS)) {
		response.headers.set(name, value);
	}
	return response;
}

export default {
	fetch(request, env): Promise<Response> {
		const { pathname } = new URL(request.url);
		if (pathname === "/api" || pathname.startsWith("/api/")) {
			return proxyToBackend(request, env);
		}
		return env.ASSETS.fetch(request);
	},
} satisfies ExportedHandler<Env>;
