const FALLBACK_DEV_PORT = 8700
const FALLBACK_PROD_PORT = 8765

const DEV_PORT = typeof __DEV_BACKEND_PORT__ === 'number' ? __DEV_BACKEND_PORT__ : FALLBACK_DEV_PORT
const PROD_PORT = typeof __PROD_BACKEND_PORT__ === 'number' ? __PROD_BACKEND_PORT__ : FALLBACK_PROD_PORT
const BACKEND_PORT = import.meta.env.DEV ? DEV_PORT : PROD_PORT

export const API_BASE = `http://127.0.0.1:${BACKEND_PORT}`

export const WS_URL = `ws://127.0.0.1:${BACKEND_PORT}/ws/chat`
