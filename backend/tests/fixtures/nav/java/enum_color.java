package com.example.model;

public enum Color {
    RED,
    GREEN,
    BLUE;

    public String hex() {
        return "#" + name().toLowerCase();
    }
}
