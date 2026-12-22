pub fn brace_count(s: &str) -> usize {
    s.chars().filter(|c| *c == '{').count()
}

pub fn quoted() -> &'static str {
    "{\"key\": \"value\"}"
}

pub fn raw_string() -> &'static str {
    r#"{"raw": true}"#
}
