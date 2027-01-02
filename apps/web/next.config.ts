import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  async redirects() {
    // Keep shared links using the short analyzer route working.
    return [{ source: "/analyzer", destination: "/bom-analyzer", permanent: false }];
  },
  async headers() {
    return ["/cadivor-home-bootstrap-v2.js", "/cadivor-workspace-bootstrap-v1.js", "/cadivor-workspace-bootstrap-v2.js"].map(source => ({
      source, headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    }));
  },
};

export default nextConfig;
