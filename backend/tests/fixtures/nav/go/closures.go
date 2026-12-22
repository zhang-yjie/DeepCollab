package calc

func MakeAdder(base int) func(int) int {
	return func(n int) int {
		return base + n
	}
}

func MakeCounter() func() int {
	count := 0
	return func() int {
		count++
		return count
	}
}
