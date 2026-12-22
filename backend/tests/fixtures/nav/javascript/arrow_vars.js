// arrow_vars.js — 各种箭头赋值
const inc = (x) => x + 1
const noop = () => {}
const pick = (obj, key) => obj[key]
let counter = (n) => n

function use() {
  return inc(1) + noop() + pick({ a: 1 }, 'a') + counter(2)
}
