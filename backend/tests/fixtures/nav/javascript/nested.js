// nested.js — 函数内嵌套函数
function outer(a) {
  function inner(b) {
    return a + b
  }
  return inner
}

class Wrapper {
  build() {
    function helper(x) {
      return x * 2
    }
    return helper
  }
}
