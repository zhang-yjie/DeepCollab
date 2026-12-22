package com.example.shapes;

public abstract class Shape {
    public abstract double area();

    public String describe() {
        return "shape: " + area();
    }
}

class Circle extends Shape {
    private final double radius;

    Circle(double radius) {
        this.radius = radius;
    }

    @Override
    public double area() {
        return Math.PI * radius * radius;
    }
}
