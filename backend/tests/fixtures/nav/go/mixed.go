package repo

import "errors"

var ErrNotFound = errors.New("not found")

type Repo struct {
	items map[string]string
}

func NewRepo() *Repo {
	return &Repo{items: make(map[string]string)}
}

func (r *Repo) Save(id, val string) error {
	if id == "" {
		return ErrNotFound
	}
	r.items[id] = val
	return nil
}

func (r *Repo) Load(id string) (string, error) {
	val, ok := r.items[id]
	if !ok {
		return "", ErrNotFound
	}
	return val, nil
}
