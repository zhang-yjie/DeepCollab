package com.example.app;

public class App {
    private final Logger log = new Logger();

    public static void main(String[] args) {
        App app = new App();
        app.run();
    }

    public void run() {
        log.info("start");
        for (int i = 0; i < 3; i++) {
            System.out.println(i);
        }
    }

    protected String version() throws IllegalStateException {
        if (log == null) throw new IllegalStateException("no log");
        return "1.0";
    }
}

class Logger {
    public void info(String msg) {
        System.out.println("[info] " + msg);
    }
}
