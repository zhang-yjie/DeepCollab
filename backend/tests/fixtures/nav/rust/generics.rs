pub fn first<T: Clone>(items: &[T]) -> Option<T> {
    items.first().cloned()
}

pub struct Wrapper<T> {
    pub inner: T,
}

impl<T> Wrapper<T> {
    pub fn get(&self) -> &T {
        &self.inner
    }
}
