package com.example.util;

public class Commented {
    // { not a block
    public int braceCount(String s) {
        /* { } */
        int n = 0;
        for (char c : s.toCharArray()) {
            if (c == '{') n++;
        }
        return n;
    }
}
