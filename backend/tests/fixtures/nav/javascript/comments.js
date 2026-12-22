// comments.js — 注释中的括号不参与配平
/* block comment with { } braces */
function strip(text) {
  // line comment with { and }
  return text.trim()
}

class Parser {
  /* method comment { } */
  parse(input) {
    // { not a block
    return input.split('{').length - 1
  }
}
