pub fn noop() {}

pub fn add(a: i64, b: i64) -> i64 { a + b }

pub struct Empty;

pub struct Single {
    pub value: i32,
}

impl Single {
    pub fn double(&self) -> i32 { self.value * 2 }
}
