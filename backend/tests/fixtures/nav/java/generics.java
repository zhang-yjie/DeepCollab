package com.example.coll;

import java.util.List;

public class Collections {
    public static <T> T first(List<T> items) {
        return items.isEmpty() ? null : items.get(0);
    }

    public static <T, U> Pair<T, U> of(T key, U value) {
        return new Pair<>(key, value);
    }

    public static class Pair<K, V> {
        public final K key;
        public final V value;

        public Pair(K key, V value) {
            this.key = key;
            this.value = value;
        }
    }
}
