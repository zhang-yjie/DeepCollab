pub struct Counter {
    value: i64,
}

impl Counter {
    pub fn new(initial: i64) -> Self {
        Counter { value: initial }
    }

    pub fn increment(&mut self) {
        self.value += 1;
    }

    pub fn value(&self) -> i64 {
        self.value
    }
}
