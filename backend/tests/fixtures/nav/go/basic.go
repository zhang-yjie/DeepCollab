package counter

func New(initial int) *Counter {
	return &Counter{value: initial}
}

type Counter struct {
	value int
}

func (c *Counter) Add(n int) {
	c.value += n
}

func (c *Counter) Value() int {
	return c.value
}
