import asyncio
import ipaddress
import httpx
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

from backend.tools.base import Tool, ToolResult
from backend.core.context import cancel_event_var

MAX_CONTENT_LENGTH = 30000
MAX_REDIRECTS = 5  




_PRIVATE_HOST_SUBNETS = [
    "127.0.0.0/8",      
    "10.0.0.0/8",       
    "172.16.0.0/12",    
    "192.168.0.0/16",   
    "169.254.0.0/16",   
    "100.64.0.0/10",    
    "0.0.0.0/8",        
    "::1/128",          
    "fc00::/7",         
    "fe80::/10",        
]
_LOCALHOST_NAMES = {"localhost", "localhost.localdomain", "metadata.google.internal"}


def _is_private_host(url: str) -> bool:
    """检查 URL host 是否指向内网/回环/元数据地址（SSRF 拦截）。"""
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return True  
    if not host:
        return True
    if host in _LOCALHOST_NAMES or host.endswith(".localhost"):
        return True
    
    
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(sub) for sub in _PRIVATE_HOST_SUBNETS)


def _dns_resolves_public(url: str) -> bool:
    """对域名做 DNS 解析并校验：任一解析 IP 落在私网/回环/元数据段 → 拦截。

    SEC-4 补充：此前只拦裸 IP/字面量 localhost，域名指向内网（如
    internal.example.com → 192.168.x.x）会直接漏过。fail-closed：
    DNS 解析失败（暂时不可用/域名不存在）同样拦截，宁误伤不放过。
    裸 IP 无需解析（_is_private_host 已按网段判断）。
    """
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True  
    except ValueError:
        pass
    if host in _LOCALHOST_NAMES or host.endswith(".localhost"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if any(ip in ipaddress.ip_network(sub) for sub in _PRIVATE_HOST_SUBNETS):
            return False
    return True


class _HTMLToTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._text_parts: list[str] = []
        self._skip = False
        self._skip_tags = {"script", "style", "svg", "noscript"}
        self._block_tags = {
            "p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
            "br", "hr", "li", "tr", "blockquote", "pre", "table",
        }
        self._in_skip = 0

    def handle_starttag(self, tag: str, attrs):
        if tag in self._skip_tags:
            self._in_skip += 1
            return
        if tag == "br":
            self._text_parts.append("\n")
        elif tag in self._block_tags:
            self._text_parts.append("\n\n")
        elif tag == "a":
            for name, val in attrs:
                if name == "href" and val:
                    self._text_parts.append("[")
                    break

    def handle_endtag(self, tag: str):
        if tag in self._skip_tags:
            self._in_skip = max(0, self._in_skip - 1)
            return
        if tag in self._block_tags:
            self._text_parts.append("\n\n")
        elif tag == "a":
            self._text_parts.append("]")

    def handle_data(self, data: str):
        if self._in_skip > 0:
            return
        self._text_parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self._text_parts)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        raw = re.sub(r"[ \t]+", " ", raw)
        return raw.strip()


def _html_to_text(html: str) -> str:
    parser = _HTMLToTextParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.get_text()


def _detect_content_type(headers: httpx.Headers, url: str) -> str:
    ct = headers.get("content-type", "").lower()
    if "text/html" in ct:
        return "html"
    if "text/plain" in ct or "text/markdown" in ct:
        return "text"
    if "json" in ct:
        return "json"
    ext = url.split("?")[0].split(".")[-1].lower()
    if ext in ("md", "txt"):
        return "text"
    if ext in ("html", "htm"):
        return "html"
    if ext in ("json",):
        return "json"
    return "unknown"


class WebFetchTool(Tool):
    name = "web_fetch"
    description = (
        "抓取指定 URL 的网页内容，返回文本/markdown。"
        "用于搜索信息、查阅文档、获取最新资料等联网场景。"
        "参数 url 必须是完整的 http(s) 地址。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "要抓取的完整 URL（必须包含 http:// 或 https://）",
            },
            "format": {
                "type": "string",
                "description": "返回格式: text（纯文本）或 html（原始HTML），默认 text",
                "enum": ["text", "html"],
            },
        },
        "required": ["url"],
    }

    async def execute(self, url: str, format: str = "text", **kwargs) -> ToolResult:
        if not url.startswith(("http://", "https://")):
            return ToolResult(success=False, message="URL 必须以 http:// 或 https:// 开头")

        
        if _is_private_host(url):
            return ToolResult(
                success=False,
                message=f"拒绝访问内网/本地地址: {url}（web_fetch 仅允许公网地址）",
                data={"blocked": True},
            )

        cancel_event = cancel_event_var.get()

        fallback_note = ""
        if format != "html":
            deepseek_enabled, deepseek_key = resolve_deepseek_web_credentials(kwargs.get("__config__"))
            if deepseek_enabled and deepseek_key:
                deepseek_result = await _deepseek_fetch(url, deepseek_key)
                if deepseek_result is not None:
                    return deepseek_result
                fallback_note = "（DeepSeek 网页抓取不可用，已回落本地抓取）"

        async def _fetch_once(client, target_url):
            """带取消点的单次 GET（保持原有取消语义）。返回 (resp, err_result)。"""
            get_task = asyncio.create_task(client.get(target_url))
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    get_task.cancel()
                    return None, ToolResult(success=False, message=f"抓取已取消: {target_url}", data={"cancelled": True})
                try:
                    resp = await asyncio.wait_for(asyncio.shield(get_task), timeout=0.2)
                    return resp, None
                except asyncio.TimeoutError:
                    continue

        try:
            async with httpx.AsyncClient(
                follow_redirects=False,
                timeout=15,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept": "text/html,application/xhtml+xml,text/plain,*/*;q=0.8",
                },
            ) as client:
                
                
                final_url = url
                resp = None
                for _hop in range(MAX_REDIRECTS):
                    if _is_private_host(final_url):
                        return ToolResult(
                            success=False,
                            message=f"拒绝访问内网/本地地址: {final_url}（web_fetch 仅允许公网地址）",
                            data={"blocked": True},
                        )
                    if not _dns_resolves_public(final_url):
                        return ToolResult(
                            success=False,
                            message=f"域名解析失败或解析到内网地址，拒绝访问: {final_url}",
                            data={"blocked": True},
                        )
                    resp, err = await _fetch_once(client, final_url)
                    if err:
                        return err
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location")
                        if not location:
                            break
                        try:
                            final_url = str(resp.url.join(location))
                        except Exception:
                            return ToolResult(success=False, message=f"重定向地址无效: {location}")
                        continue
                    break
                resp.raise_for_status()

                content_type = _detect_content_type(resp.headers, url)
                body = resp.text

                if format == "html":
                    return ToolResult(
                        success=True,
                        data={"url": url, "content": body[:MAX_CONTENT_LENGTH], "content_type": content_type},
                        message=f"已抓取 {url}（{len(body)} 字符）",
                    )

                if content_type == "html":
                    text = _html_to_text(body)
                else:
                    text = body

                if len(text) > MAX_CONTENT_LENGTH:
                    text = text[:MAX_CONTENT_LENGTH] + f"\n...(内容截断, 共 {len(text)} 字符)"

                return ToolResult(
                    success=True,
                    data={"url": url, "content": text, "content_type": content_type},
                    message=f"{fallback_note}已抓取 {url}（{len(text)} 字符）",
                )

        except httpx.HTTPStatusError as e:
            return ToolResult(success=False, message=f"HTTP {e.response.status_code}: {url}")
        except httpx.TimeoutException:
            return ToolResult(
                success=False,
                message=f"请求超时: {url}（目标站点可能在国外或不可达，可换国内可访问的镜像源/站点重试，不要重复尝试同一 URL）",
            )
        except httpx.RequestError as e:
            return ToolResult(success=False, message=f"请求失败: {e}")
        except Exception as e:
            return ToolResult(success=False, message=f"抓取失败: {type(e).__name__}: {e}")


DEEPSEEK_WEB_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_WEB_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


def resolve_deepseek_web_credentials(config: dict | None) -> tuple[bool, str]:
    """DeepSeek 网页搜索开关与 API Key。

    开关只认 config.web_search.deepseek_enabled is True（默认关闭）；
    Key 优先专属配置，留空回落内置 deepseek 供应商的 Key（含 ${ENV} 解析）。
    """
    cfg = config or {}
    ws = cfg.get("web_search")
    if not isinstance(ws, dict):
        ws = {}
    enabled = ws.get("deepseek_enabled") is True
    key = str(ws.get("deepseek_api_key") or "").strip()
    if not key:
        from backend.llm.providers import find_provider

        prov = find_provider(cfg.get("providers") or [], "deepseek") or {}
        key = str(prov.get("api_key") or "").strip()
        if key.startswith("${"):
            from backend.config.providers import credential_resolver

            key = str(credential_resolver.resolve(key) or "").strip()
    return enabled, key


async def _deepseek_fetch(url: str, api_key: str) -> ToolResult | None:
    """DeepSeek 网页抓取通道；任何失败返回 None，由调用方回落本地抓取。"""
    cancel_event = cancel_event_var.get()
    try:
        async with httpx.AsyncClient(timeout=DEEPSEEK_WEB_TIMEOUT) as client:
            task = asyncio.create_task(
                client.post(
                    f"{DEEPSEEK_WEB_BASE_URL}/tools/fetch",
                    json={"url": url},
                    headers={"Authorization": f"Bearer {api_key}"},
                )
            )
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    task.cancel()
                    return ToolResult(
                        success=False,
                        message=f"抓取已取消: {url}",
                        data={"cancelled": True},
                    )
                try:
                    resp = await asyncio.wait_for(asyncio.shield(task), timeout=0.2)
                    break
                except asyncio.TimeoutError:
                    continue
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        body = resp.json()
    except ValueError:
        return None
    content = str((body or {}).get("content") or "").strip()
    if not content:
        return None
    title = str((body or {}).get("title") or "").strip()
    total = len(content)
    if total > MAX_CONTENT_LENGTH:
        content = content[:MAX_CONTENT_LENGTH] + f"\n...(内容截断, 共 {total} 字符)"
    return ToolResult(
        success=True,
        data={
            "url": url,
            "content": content,
            "content_type": "markdown",
            "title": title,
            "source": "deepseek",
        },
        message=f"已抓取 {url}（DeepSeek，{total} 字符）" + (f"：{title}" if title else ""),
    )
