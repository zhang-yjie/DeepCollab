// mixed.js — 混合场景
import { helper } from './helper'

export function main() {
  const items = [1, 2, 3]
  const total = items.reduce((sum, n) => sum + n, 0)
  return helper(total)
}

export class Store {
  #secret = 0

  add(n) {
    this.#secret += n
  }

  get value() {
    return this.#secret
  }
}

export default main
