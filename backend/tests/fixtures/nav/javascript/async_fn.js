// async_fn.js — async 函数与 async 箭头
export async function load(url) {
  const res = await fetch(url)
  return res.json()
}

export const run = async () => {
  await load('/api')
}

class Service {
  async query() {
    return 'ok'
  }
}
