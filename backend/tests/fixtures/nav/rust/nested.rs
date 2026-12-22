pub fn outer(a: i64) -> i64 {
    fn inner(b: i64) -> i64 {
        a + b
    }
    inner(a * 2)
}

pub struct Calc;

impl Calc {
    pub fn build() -> impl Fn(i64) -> i64 {
        fn helper(x: i64) -> i64 {
            x * 3
        }
        helper
    }
}
