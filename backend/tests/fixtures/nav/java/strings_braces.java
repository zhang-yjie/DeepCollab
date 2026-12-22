package com.example.text;

public class Formatter {
    public String wrap(String s) {
        return "{" + s + "}";
    }

    public String json(String key, String value) {
        return String.format("{\"%s\": \"%s\"}", key, value);
    }

    public String multi(String s) {
        return """
                {
                  "text": "%s"
                }
                """.formatted(s);
    }
}
