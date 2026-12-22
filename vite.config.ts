import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const PORTS = JSON.parse(readFileSync(resolve(process.cwd(), 'scripts/ports.json'), 'utf8'))

                                                          
                                                                
                                                                            
                                                                 
                                                                      
                                                      
export default defineConfig({
  base: './',
  plugins: [react()],
  define: {
    __DEV_BACKEND_PORT__: JSON.stringify(PORTS.dev.backend),
    __PROD_BACKEND_PORT__: JSON.stringify(PORTS.prod.backend),
  },
  server: {
    port: PORTS.dev.frontend,
    strictPort: true,                                              
  },
})
