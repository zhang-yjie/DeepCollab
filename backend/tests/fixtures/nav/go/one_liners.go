package tiny

func Noop() {}

func Max(a, b int) int { if a > b { return a }; return b }

type Empty struct{}

type Point struct {
	X, Y int
}

func (p Point) Sum() int { return p.X + p.Y }
