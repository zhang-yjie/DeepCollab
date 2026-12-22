package util

// Trim 去除首尾空格，注释里的 { } 不参与配平
func Trim(s string) string {
	/* block comment with { } braces */
	start, end := 0, len(s)
	for start < end && (s[start] == ' ' || s[start] == '\t') {
		start++
	}
	for end > start && (s[end-1] == ' ' || s[end-1] == '\t') {
		end--
	}
	return s[start:end]
}
