package com.example.calc;

public class Calculator {
    private int total;

    public Calculator() {
        this.total = 0;
    }

    public int add(int value) {
        this.total += value;
        return this.total;
    }

    public int getTotal() {
        return this.total;
    }
}
