/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    // Proxy the FastAPI engine so the browser talks to one origin and the
    // SSE stream is not subject to CORS preflight.
    const target = process.env.ENGINE_URL || 'http://127.0.0.1:8000';
    return [{ source: '/engine/:path*', destination: `${target}/:path*` }];
  },
};
export default nextConfig;
