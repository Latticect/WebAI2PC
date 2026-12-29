import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  base: "/static/",
  plugins: [vue()],
  build: {
    outDir: "../../src/cosmos_mcp/studio/static",
    emptyOutDir: false,
    cssCodeSplit: false,
    assetsDir: "",
    rollupOptions: {
      output: {
        entryFileNames: "studio.js",
        chunkFileNames: "studio-[name].js",
        assetFileNames: (info) =>
          info.name && info.name.endsWith(".css") ? "studio.css" : "[name][extname]",
        manualChunks: undefined,
      },
    },
  },
});
