// generator.js — generator 函数与 yield
function* range(start, end) {
  for (let i = start; i <= end; i++) {
    yield i
  }
}

class Stream {
  *values() {
    yield* range(1, 3)
  }
}
