use std::collections::HashMap;

pub struct Registry {
    items: HashMap<String, i64>,
}

impl Registry {
    pub fn new() -> Self {
        Registry { items: HashMap::new() }
    }

    pub fn insert(&mut self, key: &str, val: i64) {
        self.items.insert(key.to_string(), val);
    }

    pub fn lookup(&self, key: &str) -> Option<i64> {
        self.items.get(key).copied()
    }
}

pub fn total(reg: &Registry) -> i64 {
    reg.items.values().sum()
}
