//! Module doc with { } braces

// Line comment with { braces }
pub fn trim(s: &str) -> &str {
    /* block comment { } */
    s.trim()
}

/*
   Multi-line comment
   with { } braces
*/
pub fn contains_brace(s: &str) -> bool {
    s.contains('{')
}
