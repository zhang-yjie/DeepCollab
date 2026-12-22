// basic.js — 顶层函数、类、方法、赋名箭头函数
export function greet(name) {
  return `Hello, ${name}`
}

export class Counter {
  constructor(start) {
    this.value = start
  }

  increment() {
    this.value += 1
    return this.value
  }
}

export const double = (x) => x * 2
