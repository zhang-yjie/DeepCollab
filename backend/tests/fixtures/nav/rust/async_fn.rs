pub async fn fetch(url: &str) -> Result<String, String> {
    let body = http_get(url).await?;
    Ok(body)
}

pub struct Client {
    base: String,
}

impl Client {
    pub async fn get(&self, path: &str) -> Result<String, String> {
        fetch(&format!("{}{}", self.base, path)).await
    }
}

async fn http_get(url: &str) -> Result<String, String> {
    Ok(format!("<{}>", url))
}
