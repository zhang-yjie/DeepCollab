package coll

func Map[T any, U any](items []T, fn func(T) U) []U {
	out := make([]U, 0, len(items))
	for _, it := range items {
		out = append(out, fn(it))
	}
	return out
}

type Pair[K comparable, V any] struct {
	Key   K
	Value V
}
