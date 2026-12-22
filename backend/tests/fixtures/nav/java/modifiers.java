package com.example.util;

public class Utils {
    public static final int MAX = 100;

    public static String join(String[] parts, String sep) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < parts.length; i++) {
            if (i > 0) sb.append(sep);
            sb.append(parts[i]);
        }
        return sb.toString();
    }

    private synchronized void log(String msg) {
        System.out.println(msg);
    }
}
