// strings_braces.js — 字符串/模板字符串中的括号不参与配平
function parseTemplate(tpl) {
  const pattern = '{'
  const end = '}'
  const both = `${pattern}${end}`
  return both.length
}

function regexLike() {
  const re = /{}/g
  return re.test('{}')
}

class Escaper {
  escape(text) {
    return text.replace(/\{/g, '&#123;')
  }
}
