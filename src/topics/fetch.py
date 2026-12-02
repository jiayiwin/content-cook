"""热点抓取（契约 docs/topics-spec.md §1 §2）：把用户配置的一条来源变成一组干净的热点条目，缓存到本机。

**只在用户点了「刷新热点」之后联网**：这里没有定时器、没有后台刷新，模块被 import 也不会发任何请求。

三种来源共用同一套出口（``clean_items``）：

* ``rss``：RSS 2.0 / RSS 1.0（RDF）/ Atom，用标准库 ``xml.etree.ElementTree`` 解析（按本地标签名取，不认命名空间）；
* ``json``：返回 JSON 的 HTTP 接口 + 一份字段映射（列表在哪、标题 / 链接 / 热度 / 时间 / 摘要各取哪个字段，点分路径）；
* ``plugin``：插件登记的采集器（``api.add_trend_collector``，见 docs/plugins.md），核心只管调用和清洗。

对方返回的一切都是**数据**：标题与摘要去掉标签和控制字符后当纯文本，链接只留 ``http`` / ``https``，条数、长度、
响应体大小都有上限；抓取失败只留一句人话原因，对方返回的原文不进缓存、不进界面。

防 SSRF（热点源不该指向本机或内网，跟 ``genkit.local.is_local_url`` 的用途正好相反）：

* 只认 ``http`` / ``https``，地址里不许带账号密码；
* 主机是本机 / 私网 / 链路本地 / 保留地址的字面量，或者 ``localhost``、单段主机名、``.local`` 这类内网名字，直接拒绝；
* 连之前把域名解析一遍，解析结果里有任何一个非公网地址就拒绝；连上之后再看一眼对端地址（没走代理时）；
* 不让 HTTP 库自己跟跳转：最多手动跟 ``MAX_REDIRECTS`` 次，每一跳都重新过上面的检查。

没做到的：解析和连接之间域名换了指向（DNS rebinding）在走系统代理时防不住——那时对端是代理，域名由代理解析。
不引入子进程沙箱：这里不执行任何用户上传的脚本。

测试注入点：``HTTP_GET``（一次 GET，不跟跳转）与 ``RESOLVE``（域名 → 地址列表）；都给了就完全不碰网络。
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from genkit import local as local_mod
from genkit import plugins
from genkit import settings as settings_mod
from genkit.logmask import mask

log = logging.getLogger("storystudio.topics")

MAX_BYTES = 2 * 1024 * 1024        # 一次响应最多读这么多；超了算失败，不解析半截内容
MAX_ITEMS = 50                     # 一条来源最多留多少条热点
MAX_REDIRECTS = 3
CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 10.0
TOTAL_TIMEOUT = 20.0               # 慢慢滴数据的连接也有总时限
TITLE_MAX = 200
SUMMARY_MAX = 300
URL_MAX = 2000
HEAT_TEXT_MAX = 24
FRESH_SECONDS = 6 * 3600           # 抓了多久之内算「新鲜」；之后标「过期」，但不自动重抓
MIN_INTERVAL = 60                  # 同一条来源两次抓取至少隔这么久（连点「刷新」不会连着打对方）
USER_AGENT = "ContentCook-TrendReader"   # 通用的客户端名：不带版本、机器名、用户名
KINDS = ("rss", "json", "plugin")
MAPPING_KEYS = ("items", "title", "url", "heat", "time", "summary")

STATE_FRESH, STATE_STALE, STATE_FAILED, STATE_NEVER = "fresh", "stale", "failed", "never"

# ---- 给人看的失败原因（会进缓存与任务记录，英文规则在 webui/i18n_rules.py 的 _TOPICS_RULES）
ERR_SCHEME = "来源地址只能是 http:// 或 https:// 开头的网址"
ERR_CREDENTIALS = "来源地址里不能带账号密码——这里不抓需要登录的数据"
ERR_LOCAL = "来源地址指向本机或内网：热点来源只能是公网地址"
ERR_UNREACHABLE = "连不上这个来源（超时或网络不通）——过一会儿再试，或检查地址"
ERR_REDIRECT_LOCAL = "来源把请求转到了本机或内网地址，没有跟过去"
ERR_NOT_FEED = "返回的不是合法的 RSS / Atom——确认这个地址是订阅地址而不是网页"
ERR_DTD = "这个订阅带 DTD 声明，为了安全不解析——换一个订阅地址"
ERR_NOT_JSON = "返回的不是合法的 JSON——确认这个地址是接口而不是网页"
ERR_NO_ITEMS = "来源有返回，但一条能用的热点都没有（每条至少要有标题）——检查字段映射"
ERR_PLUGIN_FAILED = "插件采集器出错了——原因记在日志里"
ERR_PLUGIN_SHAPE = "插件采集器没有返回热点列表——这是插件的问题"

# 测试注入点（None = 用真实实现）
HTTP_GET: Callable[..., "HttpResult"] | None = None
RESOLVE: Callable[[str], Iterable[str]] | None = None

_CACHE_LOCK = threading.RLock()
_REDIRECT_CODES = (301, 302, 303, 307, 308)
# 控制字符与不可见字符（零宽、行 / 段分隔、双向控制、BOM）：按码点区间拼字符类，源码里不放这些字符本身
_INVISIBLE_RANGES = ((0x00, 0x1F), (0x7F, 0x9F), (0x200B, 0x200F), (0x2028, 0x202F), (0x2060, 0x206F), (0xFEFF, 0xFEFF))
_CONTROL = re.compile("[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _INVISIBLE_RANGES) + "]")
_SPACE = re.compile(r"\s+")
_DTD = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_XML_DECL = re.compile(rb"^\s*<\?xml[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"'][^>]*\?>", re.IGNORECASE)
_NUMBER = re.compile(r"^\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*$")
# 嵌着 IPv4 的 IPv6 前缀（NAT64 / 6to4 / Teredo）：能绕到任意 IPv4 上，热点源用不着，一律不认
_V6_EMBEDDING = tuple(ipaddress.ip_network(cidr) for cidr in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"))
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".home.arpa")


class FetchError(Exception):
    """一条来源抓取失败；消息是给人看的一句原因（不带对方返回的原文）。"""


@dataclass
class HttpResult:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    truncated: bool = False
    peer: str | None = None       # 实际连上的对端地址（拿得到才有）


# ---------------------------------------------------------------------------- 地址检查


def public_ip(value: str) -> bool:
    """这个 IP 是不是公网地址：私网、回环、链路本地、运营商级 NAT、保留、组播、嵌着 IPv4 的 IPv6 都不算。"""

    try:
        ip = ipaddress.ip_address(str(value).strip().strip("[]").split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6:
        mapped = ip.ipv4_mapped
        if mapped is not None:
            ip = mapped
        elif any(ip in net for net in _V6_EMBEDDING):
            return False
    return bool(ip.is_global) and not ip.is_multicast


def url_problem(url: Any) -> str | None:
    """不联网就能判断的毛病：返回一句原因，没毛病返回 ``None``。保存来源和每一跳抓取之前都过一遍。"""

    text = str(url or "").strip()
    if not text or len(text) > URL_MAX or _CONTROL.search(text) or " " in text:
        return ERR_SCHEME
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname
        parts.port   # 端口写坏了在这里抛
    except ValueError:
        return ERR_SCHEME
    if parts.scheme not in ("http", "https") or not host:
        return ERR_SCHEME
    if parts.username is not None or parts.password is not None:
        return ERR_CREDENTIALS
    host = host.strip().rstrip(".").lower()
    if local_mod.is_local_url(text) or host == "localhost" or host.endswith(_INTERNAL_SUFFIXES):
        return ERR_LOCAL
    try:
        ipaddress.ip_address(host)
    except ValueError:
        # 不是 IP：单段主机名（nas、router）只在内网解析得出来
        return ERR_LOCAL if "." not in host else None
    return None if public_ip(host) else ERR_LOCAL


def _resolved_ok(address: str) -> bool:
    """域名**解析出来的**地址 / 实际连上的对端能不能接受：公网地址，外加 ``198.18.0.0/15``。

    后一段是基准测试保留段，公网上不路由；透明代理的 fake-ip 模式会把所有域名都解析到这一段，不放行的话开着
    这类代理的机器一条来源都抓不了。它只在「解析结果 / 对端」这一步放行——地址栏里直接写这一段的 IP 仍然拒绝。"""

    if public_ip(address):
        return True
    try:
        return ipaddress.ip_address(str(address).strip().split("%", 1)[0]) in _FAKE_IP_NET
    except ValueError:
        return False


def _proxied(url: str) -> bool:
    """这次请求会不会走系统 / 环境变量里的代理（走代理时域名由代理解析，对端地址也是代理的）。"""

    try:
        import requests

        return bool(requests.utils.get_environ_proxies(url))
    except Exception:  # noqa: BLE001 - 判断不出来就当没有代理，按更严的那条路走
        return False


def _resolve(host: str) -> list[str]:
    if RESOLVE is not None:
        return [str(a) for a in RESOLVE(host)]
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _check_resolution(url: str) -> None:
    """域名解析出来的地址必须全是公网的。解析不出来：走代理时放行（代理去解析），否则算连不上。"""

    host = (urllib.parse.urlsplit(url).hostname or "").strip().rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        return                      # 字面量 IP 在 url_problem 里判过了
    except ValueError:
        pass
    try:
        addresses = _resolve(host)
    except OSError as exc:
        if HTTP_GET is None and _proxied(url):
            return
        raise FetchError(ERR_UNREACHABLE) from exc
    if not addresses or not all(_resolved_ok(a) for a in addresses):
        raise FetchError(ERR_LOCAL)


# ---------------------------------------------------------------------------- 一次 GET


def _peer_of(response: Any) -> str | None:
    """已经连上的对端地址；不同版本的 HTTP 库放的位置不一样，拿不到就算了（不因此失败）。"""

    for path in (("raw", "connection", "sock"), ("raw", "_connection", "sock"), ("raw", "_fp", "fp", "raw", "_sock")):
        node = response
        for name in path:
            node = getattr(node, name, None)
            if node is None:
                break
        if node is not None:
            try:
                return str(node.getpeername()[0])
            except Exception:  # noqa: BLE001
                continue
    return None


def _no_credentials(request: Any) -> Any:
    return request


def _http_get(url: str, *, timeout: tuple[float, float] = (CONNECT_TIMEOUT, READ_TIMEOUT), max_bytes: int = MAX_BYTES) -> HttpResult:
    """真实的一次 GET：不带任何凭据与 cookie，不跟跳转，流式读到上限为止。"""

    import requests

    headers = {"User-Agent": USER_AGENT,
               "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, application/json;q=0.9, */*;q=0.5"}
    deadline = time.monotonic() + TOTAL_TIMEOUT
    try:
        # auth 给一个什么都不做的函数：不给的话 requests 会去读用户的 ~/.netrc，把里面存的账号带给同名主机
        with requests.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=False,
                          auth=_no_credentials) as response:
            peer = None if _proxied(url) else _peer_of(response)
            chunks: list[bytes] = []
            size, truncated = 0, False
            if response.status_code not in _REDIRECT_CODES:
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > max_bytes:
                        truncated = True
                        break
                    if time.monotonic() > deadline:
                        raise FetchError(ERR_UNREACHABLE)
                    chunks.append(chunk)
            return HttpResult(response.status_code, {k.lower(): v for k, v in response.headers.items()},
                              b"".join(chunks), truncated, peer)
    except requests.RequestException as exc:
        log.info("trend source fetch failed: %s", mask(f"{type(exc).__name__}: {exc}")[:300])
        raise FetchError(ERR_UNREACHABLE) from exc


def fetch_bytes(url: str) -> bytes:
    """按防 SSRF 的规矩取一个地址的内容。失败抛 :class:`FetchError`（一句人话）。"""

    current = str(url or "").strip()
    get = HTTP_GET or _http_get
    for hop in range(MAX_REDIRECTS + 1):
        problem = url_problem(current)
        if problem:
            raise FetchError(problem if hop == 0 else ERR_REDIRECT_LOCAL)
        try:
            _check_resolution(current)
        except FetchError as exc:
            if hop and str(exc) == ERR_LOCAL:
                raise FetchError(ERR_REDIRECT_LOCAL) from exc
            raise
        result = get(current, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), max_bytes=MAX_BYTES)
        if result.peer and not _resolved_ok(result.peer):
            raise FetchError(ERR_REDIRECT_LOCAL if hop else ERR_LOCAL)
        if result.status in _REDIRECT_CODES:
            location = str((result.headers or {}).get("location") or "").strip()
            if not location:
                raise FetchError(f"来源返回了 HTTP {result.status}，没有给出内容")
            current = urllib.parse.urljoin(current, location)
            continue
        if not 200 <= result.status < 300:
            raise FetchError(f"来源返回了 HTTP {result.status}，没有给出内容")
        if result.truncated or len(result.body) > MAX_BYTES:
            raise FetchError(f"来源返回的内容超过 {MAX_BYTES // 1024 // 1024} MB，没有读完——换一个只给列表的地址")
        return result.body
    raise FetchError(f"来源连着转了 {MAX_REDIRECTS} 次以上地址，没有再跟")


# ---------------------------------------------------------------------------- 清洗


class _TextOnly(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def plain_text(value: Any, limit: int) -> str:
    """任意值 → 一行纯文本：去标签、解实体、去控制字符与零宽字符、压空白、截断。"""

    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    text = str(value)
    if "<" in text and ">" in text:
        parser = _TextOnly()
        try:
            parser.feed(text)
            parser.close()
            text = " ".join(parser.parts)
        except Exception:  # noqa: BLE001 - 标签烂到解析器都吃不下：把尖括号里的东西整段去掉
            text = re.sub(r"<[^>]*>", " ", text)
    elif "&" in text:
        text = html.unescape(text)
    text = _SPACE.sub(" ", _CONTROL.sub(" ", text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def safe_link(value: Any) -> str:
    """只留 http / https 的绝对地址；别的协议（javascript:、data:、file:…）、带空白或控制字符的一律丢掉。"""

    text = str(value or "").strip()
    if not text or len(text) > URL_MAX or _CONTROL.search(text) or _SPACE.search(text):
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    return text if parts.scheme in ("http", "https") and parts.netloc else ""


def to_iso(value: Any) -> str | None:
    """时间 → UTC 的 ISO 8601 字符串。认 Unix 秒 / 毫秒、RFC 822（RSS）、ISO 8601（Atom）；认不出给 ``None``。"""

    if value is None or isinstance(value, bool):
        return None
    moment: datetime | None = None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\s*\d{9,13}\s*", value)):
        number = float(value)
        if number > 1e11:
            number /= 1000.0
        try:
            moment = datetime.fromtimestamp(number, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            try:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
            except ValueError:
                return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if not 2000 <= moment.year <= 2100:
        return None
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _heat(value: Any) -> tuple[float | int | None, str]:
    """热度：是数就留数（界面按它排序），不是数就留一小段原文（「爆」「1.2 万」这种，只展示、不参与排序）。"""

    if value is None or isinstance(value, (bool, dict, list)):
        return None, ""
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")) or value < 0:
            return None, ""
        return (int(value) if float(value).is_integer() else float(value)), ""
    text = plain_text(value, HEAT_TEXT_MAX)
    match = _NUMBER.match(text)
    if match:
        number = float(match.group(1).replace(",", ""))
        return (int(number) if number.is_integer() else number), ""
    return None, text


def clean_items(raw_items: Iterable[Any], source_id: str) -> list[dict[str, Any]]:
    """各种来源的原始条目 → 统一形状 ``{id, title, url, heat, heat_text, published_at, summary}``。

    没有标题的丢掉；同一条来源里标题和链接都一样的只留第一条；最多 ``MAX_ITEMS`` 条。"""

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        title = plain_text(raw.get("title"), TITLE_MAX)
        if not title:
            continue
        url = safe_link(raw.get("url"))
        key = (title, url)
        if key in seen:
            continue
        seen.add(key)
        heat, heat_text = _heat(raw.get("heat"))
        digest = hashlib.sha1(f"{source_id}\n{title}\n{url}".encode("utf-8")).hexdigest()[:12]   # noqa: S324 - 只当条目 id
        out.append({"id": digest, "title": title, "url": url, "heat": heat, "heat_text": heat_text,
                    "published_at": to_iso(raw.get("time")), "summary": plain_text(raw.get("summary"), SUMMARY_MAX)})
        if len(out) >= MAX_ITEMS:
            break
    return out


# ---------------------------------------------------------------------------- 解析：RSS / Atom


def _local_name(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _parse_xml(body: bytes) -> ET.Element:
    if _DTD.search(body):
        # 带 DTD 就能定义实体：实体展开炸弹、外部实体都从这里来。订阅用不着它，直接不解析
        raise FetchError(ERR_DTD)
    try:
        return ET.fromstring(body)
    except (ET.ParseError, ValueError):
        # expat 不认多字节的老编码（GBK 之类）：按声明的编码自己解成文本、去掉声明再试一次
        match = _XML_DECL.match(body)
        if match:
            try:
                text = body.decode(match.group(1).decode("ascii"), "replace")
                return ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1))
            except (LookupError, ET.ParseError, ValueError):
                pass
        raise FetchError(ERR_NOT_FEED) from None


def parse_feed(body: bytes) -> list[dict[str, Any]]:
    """RSS 2.0 / RSS 1.0 / Atom → 原始条目（还没清洗）。不是订阅就抛 :class:`FetchError`。"""

    root = _parse_xml(body)
    if _local_name(root.tag) not in ("rss", "feed", "rdf"):
        raise FetchError(ERR_NOT_FEED)
    items: list[dict[str, Any]] = []
    for node in root.iter():
        if _local_name(node.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        link = ""
        for child in node:
            name = _local_name(child.tag)
            if name == "link":
                href = child.get("href")
                if href is not None:                       # Atom：<link rel="alternate" href="…"/>
                    if (child.get("rel") or "alternate") == "alternate" and not link:
                        link = href
                elif not link:                             # RSS：<link>…</link>
                    link = (child.text or "").strip()
            elif name in ("title", "description", "summary", "content", "pubdate", "published", "updated", "date"):
                fields.setdefault(name, "".join(child.itertext()))
        items.append({
            "title": fields.get("title"), "url": link,
            "time": fields.get("pubdate") or fields.get("published") or fields.get("updated") or fields.get("date"),
            "summary": fields.get("description") or fields.get("summary") or "",
        })
        if len(items) >= MAX_ITEMS * 2:    # 多读一些给去重留余量；再多就不看了
            break
    return items


# ---------------------------------------------------------------------------- 解析：JSON + 字段映射


def dig(value: Any, path: str) -> Any:
    """点分路径取值：``data.list``、``data.cards.0.content``；路上断了给 ``None``。空路径 = 值本身。"""

    for part in [p for p in str(path or "").split(".") if p != ""]:
        if isinstance(value, Mapping):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def parse_json(body: bytes, mapping: Mapping[str, Any]) -> list[dict[str, Any]]:
    """JSON 响应 + 字段映射 → 原始条目。"""

    try:
        data = json.loads(body.decode("utf-8-sig", "replace"))
    except ValueError:
        raise FetchError(ERR_NOT_JSON) from None
    path = str(mapping.get("items") or "")
    rows = dig(data, path)
    if not isinstance(rows, list):
        where = path or "（根）"
        raise FetchError(f"按字段映射没找到热点列表（items 写的是「{where}」）——对照这个接口现在返回的结构改映射")
    items: list[dict[str, Any]] = []
    for row in rows[: MAX_ITEMS * 2]:
        if not isinstance(row, Mapping):
            continue
        items.append({key: dig(row, str(mapping.get(key) or "")) if mapping.get(key) else None
                      for key in ("title", "url", "heat", "time", "summary")})
    return items


# ---------------------------------------------------------------------------- 一条来源


def _collect_plugin(source: Mapping[str, Any]) -> list[Any]:
    collector_id = str(source.get("collector") or "")
    plugins.ensure_loaded()
    collector = plugins.trend_collectors().get(collector_id)
    if collector is None:
        raise FetchError(f"这条来源要用的采集器「{collector_id}」没有加载——装好提供它的插件后重启")
    try:
        rows = collector["fetch"](dict(source.get("options") or {}))
    except Exception as exc:  # noqa: BLE001 - 插件怎么坏都只坏这一条来源
        log.warning("trend collector %s failed: %s", collector_id, mask(f"{type(exc).__name__}: {exc}")[:300])
        raise FetchError(ERR_PLUGIN_FAILED) from exc
    if not isinstance(rows, (list, tuple)):
        raise FetchError(ERR_PLUGIN_SHAPE)
    return list(rows)[: MAX_ITEMS * 2]


def fetch_source(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    """抓一条来源，返回清洗好的热点；失败抛 :class:`FetchError`。一条来源恰好一次请求（跳转另算，最多 3 跳）。"""

    kind = str(source.get("kind") or "")
    if kind == "plugin":
        raw = _collect_plugin(source)
    elif kind == "json":
        raw = parse_json(fetch_bytes(str(source.get("url") or "")), source.get("mapping") or {})
    else:
        raw = parse_feed(fetch_bytes(str(source.get("url") or "")))
    items = clean_items(raw, str(source.get("id") or ""))
    if not items:
        raise FetchError(ERR_NO_ITEMS)
    return items


# ---------------------------------------------------------------------------- 本机缓存


def cache_path() -> Path:
    return settings_mod.home_dir() / "topic_trends.json"


def load_cache() -> dict[str, Any]:
    path = cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sources": {}}
    sources = data.get("sources") if isinstance(data, dict) else None
    return {"sources": {str(k): v for k, v in sources.items() if isinstance(v, dict)} if isinstance(sources, dict) else {}}


def save_cache(cache: Mapping[str, Any]) -> Path:
    from storyvideo.state import atomic_write_json

    return atomic_write_json(cache_path(), {"version": 1, "sources": dict(cache.get("sources") or {})})


def forget(source_id: str) -> None:
    """来源删掉了：它的缓存也一起清掉。"""

    with _CACHE_LOCK:
        cache = load_cache()
        if cache["sources"].pop(str(source_id), None) is not None:
            save_cache(cache)


def refresh(sources: Iterable[Mapping[str, Any]], *, force: bool = False, now: float | None = None,
            note: Callable[..., None] | None = None) -> dict[str, Any]:
    """把给定的来源各抓一次，写进缓存。返回 ``{fetched: [{id, count}], skipped: [{id, wait}], failed: [{id, error}]}``。

    * 一条失败不拖累其余；失败的来源保留上一次成功抓到的条目（界面上标「过期 / 失败」），只更新失败原因。
    * ``MIN_INTERVAL`` 秒内抓过的跳过（``force`` 除外）：连点「刷新」不会连着打对方。
    * 不重试：失败了就是失败了，等用户下一次点。
    """

    rows = [s for s in sources if isinstance(s, Mapping) and s.get("id")]
    result: dict[str, Any] = {"fetched": [], "skipped": [], "failed": []}
    for index, source in enumerate(rows, 1):
        sid = str(source["id"])
        stamp = time.time() if now is None else float(now)
        with _CACHE_LOCK:
            entry = dict(load_cache()["sources"].get(sid) or {})
        waited = stamp - float(entry.get("attempted_at") or 0)
        if not force and 0 <= waited < MIN_INTERVAL:
            result["skipped"].append({"id": sid, "wait": int(MIN_INTERVAL - waited) + 1})
            continue
        if note:
            note(progress={"done": index - 1, "total": len(rows), "current": str(source.get("name") or sid)})
        try:
            items = fetch_source(source)
        except FetchError as exc:
            entry.update({"status": "failed", "error": str(exc), "attempted_at": stamp})
            result["failed"].append({"id": sid, "error": str(exc)})
        else:
            entry = {"status": "ok", "error": "", "attempted_at": stamp, "fetched_at": stamp, "items": items}
            result["fetched"].append({"id": sid, "count": len(items)})
        with _CACHE_LOCK:
            cache = load_cache()
            cache["sources"][sid] = entry
            save_cache(cache)
    return result


def state_of(entry: Mapping[str, Any] | None, now: float | None = None) -> str:
    """一条来源的缓存状态：``never``（没抓过）/ ``failed``（最近一次失败）/ ``stale``（过期）/ ``fresh``。"""

    if not entry or not entry.get("attempted_at"):
        return STATE_NEVER
    if entry.get("status") == "failed":
        return STATE_FAILED
    age = (time.time() if now is None else float(now)) - float(entry.get("fetched_at") or 0)
    return STATE_STALE if age > FRESH_SECONDS else STATE_FRESH


def trends_view(sources: Iterable[Mapping[str, Any]], *, now: float | None = None) -> list[dict[str, Any]]:
    """按来源列出缓存里的热点与状态（只读本机文件，不联网）。失败的来源如果以前抓成过，旧条目照样给出。"""

    cache = load_cache()["sources"]
    out: list[dict[str, Any]] = []
    for source in sources:
        sid = str(source.get("id") or "")
        entry = cache.get(sid) or {}
        items = [dict(item, source=sid) for item in entry.get("items") or () if isinstance(item, Mapping)]
        out.append({
            "source": sid, "name": str(source.get("name") or sid), "kind": str(source.get("kind") or ""),
            "state": state_of(entry, now), "error": str(entry.get("error") or "") if entry.get("status") == "failed" else "",
            "fetched_at": entry.get("fetched_at"), "attempted_at": entry.get("attempted_at"),
            "count": len(items), "items": items,
        })
    return out


__all__ = [
    "MAX_BYTES", "MAX_ITEMS", "MAX_REDIRECTS", "FRESH_SECONDS", "MIN_INTERVAL", "KINDS", "MAPPING_KEYS", "USER_AGENT",
    "STATE_FRESH", "STATE_STALE", "STATE_FAILED", "STATE_NEVER", "FetchError", "HttpResult", "HTTP_GET", "RESOLVE",
    "public_ip", "url_problem", "fetch_bytes", "plain_text", "safe_link", "to_iso", "clean_items", "parse_feed", "dig",
    "parse_json", "fetch_source", "cache_path", "load_cache", "save_cache", "forget", "refresh", "state_of", "trends_view",
]
