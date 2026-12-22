pub enum Status {
    Active,
    Inactive,
    Pending { reason: String },
}

pub struct Point {
    pub x: f64,
    pub y: f64,
}

pub struct Labeled {
    pub label: String,
    pub point: Point,
}
