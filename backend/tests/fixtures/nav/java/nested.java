package com.example.model;

public class Outer {
    private int count;

    public class Inner {
        public int bump() {
            count++;
            return count;
        }
    }

    public static class Nested {
        public static String tag() {
            return "nested";
        }
    }
}
