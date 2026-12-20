import workersLint from "@cloudflare/oxlint-config/vite-plus";
import { cloudflare } from "@cloudflare/vite-plugin";
import { defineConfig } from "vite-plus";

// Security headers for the static frontend, matching frontend/nginx.conf.
// Workers Static Assets applies a `_headers` file from the asset output.
const SECURITY_HEADERS = `/*
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  Referrer-Policy: same-origin
  Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' https: wss:; worker-src 'self' blob:; frame-src 'self' blob:; object-src 'self' blob:; frame-ancestors 'none';
`;

export default defineConfig({
	// The frontend builds separately (npm run build:frontend); its output is copied
	// into the asset output as-is, so the frontend's own build stays unchanged.
	publicDir: "../frontend/dist",
	plugins: [
		cloudflare(),
		{
			name: "docchat-security-headers",
			apply: "build",
			generateBundle() {
				if (this.environment.name !== "client") {
					return;
				}
				this.emitFile({ type: "asset", fileName: "_headers", source: SECURITY_HEADERS });
			},
		},
	],
	fmt: { useTabs: true },
	lint: {
		extends: [workersLint],
		env: workersLint.env,
		ignorePatterns: workersLint.ignorePatterns,
		options: { typeAware: true, typeCheck: true },
		overrides: [
			{
				// `import * as entrypoint` lets defineConfig infer the Worker's types.
				files: ["cloudflare.config.ts"],
				rules: { "import/no-namespace": "off" },
			},
			{
				files: ["src/**"],
				rules: {
					"no-console": ["error", { allow: ["log", "warn", "error"] }],
				},
			},
		],
	},
});
