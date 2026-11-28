// Address of the backend API during development. The dev server forwards /api to it,
// so the browser talks to one origin and no CORS setup is needed.
const apiTarget = process.env.ALPHEUS_API_TARGET || 'http://127.0.0.1:8000/api'

export default defineNuxtConfig({
  compatibilityDate: '2025-07-15',
  // The feed is a private single-user app: no SEO, so it runs as a client-side app
  // and builds to static files (no Node server in production).
  ssr: false,
  devtools: { enabled: false },
  css: ['~/assets/css/main.css'],
  app: {
    head: {
      title: 'Alpheus',
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1' },
        // Colour of the browser bar on phones; the accent colour of the interface.
        { name: 'theme-color', content: '#1f6feb' },
      ],
      link: [{ rel: 'icon', type: 'image/svg+xml', href: '/favicon.svg' }],
      // Applies the theme the reader picked (composables/useTheme.ts) before the page draws.
      script: [{
        innerHTML: 'try{var t=localStorage.getItem("alpheus.theme");'
          + 'if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}catch(e){}',
      }],
    },
  },
  runtimeConfig: {
    public: {
      apiBase: '/api',
    },
  },
  nitro: {
    devProxy: {
      // The proxy removes the matched "/api" prefix, so the target must repeat it.
      '/api': { target: apiTarget, changeOrigin: true },
    },
  },
})
