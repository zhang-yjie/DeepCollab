package text

func Quote(s string) string {
	return "{" + s + "}"
}

func Raw() string {
	return `{"a": 1}`
}

func BraceCount(s string) int {
	n := 0
	for _, r := range s {
		if r == '{' {
			n++
		}
	}
	return n
}
