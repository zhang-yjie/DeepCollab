import { createStore, useStore } from './createStore'

interface LightboxState {
  src: string | null
}

export const lightboxStore = createStore<LightboxState>({ src: null })

export function openLightbox(src: string) {
  lightboxStore.set({ src })
}

export function closeLightbox() {
  lightboxStore.set({ src: null })
}

export function useLightbox(): string | null {
  return useStore(lightboxStore, (s) => s.src)
}
