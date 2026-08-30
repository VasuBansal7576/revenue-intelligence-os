import type { NextConfig } from "next";
import path from "node:path";

const nextConfig: NextConfig = {
  agentRules: false,
  allowedDevOrigins: ["127.0.0.1"],
  devIndicators: false,
  outputFileTracingRoot: path.join(process.cwd(), "../.."),
  transpilePackages: [
    "@causal-deal/types"
  ],
  async rewrites() {
    const configured = process.env.CDI_API_BASE_URL;
    if (!configured) return [];
    const apiUrl = new URL(configured);
    if (
      !["http:", "https:"].includes(apiUrl.protocol) ||
      apiUrl.username ||
      apiUrl.password ||
      apiUrl.pathname !== "/" ||
      apiUrl.search ||
      apiUrl.hash
    ) {
      throw new Error("CDI_API_BASE_URL must be an HTTP or HTTPS origin without credentials or a path.");
    }
    const apiBaseUrl = apiUrl.origin;
    return {
      beforeFiles: [
        { source: "/staging/:path*", destination: `${apiBaseUrl}/staging/:path*` },
        { source: "/api/export", destination: `${apiBaseUrl}/api/export` },
        { source: "/api/me", destination: `${apiBaseUrl}/api/me` }
      ]
    };
  }
};

export default nextConfig;
