// object_methods.js — 对象字面量方法（不算顶层符号）
const api = {
  get(path) {
    return request(path, 'GET')
  },
  post(path) {
    return request(path, 'POST')
  },
}

function request(path, method) {
  return fetch(path, { method })
}
