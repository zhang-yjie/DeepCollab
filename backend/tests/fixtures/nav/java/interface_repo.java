package com.example.model;

public interface Repository {
    String find(String id);

    default void save(String id, String value) {
        System.out.println(id + value);
    }
}
