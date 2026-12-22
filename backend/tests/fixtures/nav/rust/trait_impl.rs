pub trait Speaker {
    fn speak(&self) -> String;
    fn name(&self) -> &str;
}

pub struct Dog {
    name: String,
}

impl Speaker for Dog {
    fn speak(&self) -> String {
        format!("{}: woof", self.name)
    }

    fn name(&self) -> &str {
        &self.name
    }
}
