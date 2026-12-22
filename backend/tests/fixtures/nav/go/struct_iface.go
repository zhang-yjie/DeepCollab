package store

type KVStore interface {
	Get(key string) (string, bool)
	Set(key, value string) error
}

type memoryStore struct {
	data map[string]string
}

func NewMemoryStore() KVStore {
	return &memoryStore{data: make(map[string]string)}
}

func (m *memoryStore) Get(key string) (string, bool) {
	v, ok := m.data[key]
	return v, ok
}

func (m *memoryStore) Set(key, value string) error {
	m.data[key] = value
	return nil
}
