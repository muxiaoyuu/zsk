import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const { VITE_DEV_PROXY_TARGET: target } = loadEnv(mode, process.cwd());
  return {
    server: {
      host: "127.0.0.1",
      proxy: target ? { "/api": { target } } : undefined,
    },
  };
});
