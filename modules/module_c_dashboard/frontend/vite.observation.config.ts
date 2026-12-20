import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// Only the explicit local observation command builds this self-contained viewer.
export default defineConfig({
  plugins: [vue()],
  envFile: false,
  publicDir: false,
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    lib: {
      entry: 'src/observation.ts', name: 'NanhuObservation', formats: ['iife'],
      fileName: () => 'observation.js', cssFileName: 'observation'
    }
  }
})
