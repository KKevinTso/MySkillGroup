#!/usr/bin/env python3
"""把一篇已有查看权限的飞书新版文档复刻成本地 Markdown。

读取页面渲染用的 client_vars，不调用导出接口。Cookie 只从文件读取，不打印。
"""

from __future__ import annotations

import argparse
import gzip
import http.cookiejar
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Optional


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
OP_RE = re.compile(r"(\*[0-9a-z]+|\|[0-9a-z]+|\+[0-9a-z]+|=[0-9a-z]+)")
URL_RE = re.compile(r"^(https?:|mailto:|tel:|/)", re.I)
HEADINGS = {f"heading{level}": level for level in range(1, 10)}
LISTS = {"bullet", "ordered", "todo"}
PLACEHOLDER_TYPES = {
    "sheet": "内嵌电子表格",
    "bitable": "内嵌多维表格",
    "whiteboard": "画板",
    "diagram": "图示",
    "mindnote": "思维笔记",
    "iframe": "内嵌网页",
    "synced_reference": "同步块",
    "synced_source": "同步块",
    "chat_card": "群名片",
    "jira": "Jira 问题",
    "okr": "OKR",
    "task": "任务",
    "view": "内嵌视图",
    "isv": "小组件",
    "file": "附件",
}
MAX_PAGES = 500
MAX_IMAGE_BYTES = 30 * 1024 * 1024


class LoginRequired(RuntimeError):
    """当前环境打不开这篇文档。"""


class DocFetchError(RuntimeError):
    """正文接口返回了错误，或文档类型不是新版文档。"""


class PermissivePolicy(http.cookiejar.DefaultCookiePolicy):
    def return_ok_expires(self, cookie, request):
        return True


def parse_doc_url(url: str) -> dict:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DocFetchError(f"不是有效的文档链接: {url}")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise DocFetchError(f"链接里没有文档 token: {url}")
    kind = parts[0].lower()
    token = parts[1]
    if kind not in {"docx", "wiki", "docs"}:
        raise DocFetchError(
            f"链接类型是 {kind}，本工具只复刻新版文档（docx）和知识库里的新版文档（wiki）。"
        )
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return {
        "origin": origin,
        "host": parsed.hostname or parsed.netloc,
        "secure": parsed.scheme == "https",
        "kind": kind,
        "token": token,
        "url": f"{origin}/{kind}/{token}",
    }


def _cookie(name: str, value: str, domain: str, secure: bool) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=secure,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


def _add_header_cookies(jar: http.cookiejar.CookieJar, header: str, host: str, secure: bool) -> None:
    if header.lower().startswith("cookie:"):
        header = header.split(":", 1)[1].strip()
    for part in header.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if name:
            jar.set_cookie(_cookie(name, value, host, secure))


def load_cookie_jar(path: str, host: str, secure: bool = True) -> http.cookiejar.CookieJar:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise DocFetchError(f"找不到 Cookie 文件: {file_path}")
    try:
        text = file_path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise DocFetchError(f"读不到 Cookie 文件: {error.strerror or 'IO 错误'}") from None
    if not text:
        raise DocFetchError("Cookie 文件是空的。")
    jar = http.cookiejar.CookieJar(policy=PermissivePolicy())
    if text.startswith("{") or text.startswith("["):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            raise DocFetchError("Cookie JSON 解析失败。") from None
        if isinstance(payload, dict):
            header = payload.get("cookie") or payload.get("Cookie")
            if not isinstance(header, str):
                raise DocFetchError("Cookie JSON 里没有 cookie 字符串。")
            _add_header_cookies(jar, header, host, secure)
            return jar
        if not isinstance(payload, list):
            raise DocFetchError("Cookie JSON 格式无法识别。")
        for item in payload:
            if not isinstance(item, dict) or "name" not in item or "value" not in item:
                raise DocFetchError("Cookie JSON 格式无法识别。")
            domain = str(item.get("domain") or host).lstrip()
            jar.set_cookie(_cookie(str(item["name"]), str(item["value"]), domain, secure))
        return jar

    lines = [line for line in text.splitlines() if line.strip()]
    netscape = any(
        line.count("\t") >= 6 and not line.startswith("#") for line in lines
    )
    if netscape or text.startswith("# Netscape") or text.startswith("# HTTP Cookie File"):
        jar = http.cookiejar.MozillaCookieJar(policy=PermissivePolicy())
        try:
            jar.load(str(file_path), ignore_discard=True, ignore_expires=True)
        except (OSError, http.cookiejar.LoadError):
            raise DocFetchError("Netscape Cookie 文件解析失败。") from None
        return jar
    _add_header_cookies(jar, " ".join(lines), host, secure)
    if not list(jar):
        raise DocFetchError("Cookie 文件里没有 name=value。")
    return jar


def csrf_token(jar: http.cookiejar.CookieJar) -> str:
    for cookie in jar:
        if cookie.name in {"_csrf_token", "csrf_token"}:
            return cookie.value
    return ""


def is_login_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.netloc.startswith("accounts.") or "/accounts/page/login" in parsed.path


def decode_body(response) -> bytes:
    raw = response.read()
    if response.headers.get("Content-Encoding", "").lower() == "gzip" or raw.startswith(b"\x1f\x8b"):
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    return raw


def request(opener, url: str, *, referer: str, jar, accept: str) -> tuple[str, bytes, str]:
    headers = {
        "Accept": accept,
        "Accept-Encoding": "gzip, deflate",
        "Referer": referer,
        "User-Agent": USER_AGENT,
    }
    token = csrf_token(jar)
    if token:
        headers["X-CSRFToken"] = token
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(req, timeout=60) as response:
            final_url = response.geturl()
            content_type = response.headers.get("Content-Type", "")
            return final_url, decode_body(response), content_type
    except urllib.error.HTTPError as error:
        final_url = error.geturl() or url
        content_type = error.headers.get("Content-Type", "") if error.headers else ""
        body = decode_body(error)
        if error.code in {401, 403} and not body:
            raise LoginRequired(login_message(final_url)) from None
        return final_url, body, content_type


def login_message(final_url: str) -> str:
    return (
        "这篇文档需要登录后才能查看。当前环境打开链接到不了正文"
        + (f"（跳到了 {urllib.parse.urlparse(final_url).netloc}）。" if final_url else "。")
        + "请把已经能打开它的浏览器 Cookie 存成本地文件，用 --cookie-file 指向该文件。"
        + "不要把 Cookie 贴到对话里。"
    )


def parse_json_object(text: str, start: int) -> dict:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : index + 1])
    raise DocFetchError("页面里的 clientVars 不完整。")


def extract_client_vars(html: str) -> Optional[dict]:
    marker = html.find("clientVars")
    if marker < 0:
        return None
    brace = html.find("{", marker)
    if brace < 0 or brace - marker > 80:
        return None
    try:
        payload = parse_json_object(html, brace)
    except (DocFetchError, json.JSONDecodeError):
        return None
    return normalize_payload(payload)


def normalize_payload(payload: dict) -> Optional[dict]:
    if not isinstance(payload, dict):
        return None
    if "clientVars" in payload and isinstance(payload["clientVars"], dict):
        payload = payload["clientVars"]
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict) or "block_map" not in data:
        return None
    code = payload.get("code", 0)
    return {
        "code": code,
        "message": payload.get("message") or payload.get("msg") or "",
        "data": data,
    }


def looks_like_login_html(html: str, final_url: str) -> bool:
    if is_login_url(final_url):
        return True
    sample = html[:4000]
    return "suite-passport" in sample or "/accounts/page/login" in sample


def client_vars_url(info: dict, doc_token: str, *, cursor: str = "", block_id: str = "", mode: int = 7) -> str:
    params = {
        "id": doc_token,
        "mode": str(mode),
        "limit": "239",
    }
    if cursor:
        params["cursor"] = cursor
    if block_id:
        params["block_id"] = block_id
    wiki = info.get("wiki") or {}
    if wiki:
        params["container_type"] = "wiki2.0"
        params["container_id"] = wiki["token"]
        if wiki.get("space_id"):
            params["wiki_space_id"] = wiki["space_id"]
    return f"{info['origin']}/space/api/docx/pages/client_vars?{urllib.parse.urlencode(params)}"


def fetch_client_page(opener, jar, info: dict, doc_token: str, **kwargs) -> dict:
    final_url, body, content_type = request(
        opener,
        client_vars_url(info, doc_token, **kwargs),
        referer=info["url"],
        jar=jar,
        accept="application/json, text/plain, */*",
    )
    text = body.decode("utf-8", errors="replace")
    if "json" not in content_type and text.lstrip().startswith("<"):
        if looks_like_login_html(text, final_url):
            raise LoginRequired(login_message(final_url))
        raise DocFetchError("正文接口返回的不是 JSON。")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        if looks_like_login_html(text, final_url):
            raise LoginRequired(login_message(final_url)) from None
        raise DocFetchError("正文接口返回的不是 JSON。") from error
    if payload.get("code") not in (0, None):
        message = str(payload.get("message") or payload.get("msg") or "")
        if any(word in message.lower() for word in ("login", "auth", "未登录", "登录")):
            raise LoginRequired(login_message(final_url))
        raise DocFetchError(f"正文接口返回 code={payload.get('code')} {message}".strip())
    normalized = normalize_payload(payload)
    if normalized is None:
        raise DocFetchError("正文接口没有返回 block_map。")
    return normalized


def resolve_wiki(opener, jar, info: dict) -> dict:
    url = f"{info['origin']}/space/api/wiki/v2/tree/get_node/?wiki_token={urllib.parse.quote(info['token'])}"
    final_url, body, content_type = request(
        opener,
        url,
        referer=info["url"],
        jar=jar,
        accept="application/json, text/plain, */*",
    )
    text = body.decode("utf-8", errors="replace")
    if looks_like_login_html(text, final_url):
        raise LoginRequired(login_message(final_url))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise DocFetchError("知识库节点接口没有返回 JSON。") from error
    if payload.get("code") not in (0, None):
        message = str(payload.get("message") or payload.get("msg") or "")
        if any(word in message.lower() for word in ("login", "auth", "未登录", "登录")):
            raise LoginRequired(login_message(final_url))
        raise DocFetchError(f"知识库节点接口返回 code={payload.get('code')} {message}".strip())
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    node = data.get("node") if isinstance(data.get("node"), dict) else data
    obj_token = node.get("obj_token") or node.get("objToken")
    if not obj_token:
        raise DocFetchError("知识库节点里没有文档 token。")
    obj_type = str(node.get("obj_type") or node.get("objType") or "")
    if obj_type and obj_type not in {"docx", "22", "doc", "2"}:
        raise DocFetchError(f"知识库节点类型是 {obj_type}，不是新版文档。")
    return {
        "token": info["token"],
        "obj_token": obj_token,
        "obj_type": obj_type,
        "space_id": str(node.get("space_id") or node.get("spaceId") or ""),
        "title": node.get("title") or "",
    }


def merge_page(merged: dict, page: dict) -> None:
    data = page["data"]
    block_map = data.get("block_map") or {}
    merged["block_map"].update(block_map)
    for block_id in data.get("block_sequence") or []:
        if block_id not in merged["seen_sequence"]:
            merged["seen_sequence"].add(block_id)
            merged["block_sequence"].append(block_id)
    for key in ("mention_page_title", "external_mention_url", "meta_map"):
        value = data.get(key)
        if isinstance(value, dict):
            merged[key].update(value)


def fetch_document(opener, jar, info: dict, sleep_seconds: float) -> dict:
    final_url, body, _content_type = request(
        opener,
        info["url"],
        referer=info["url"],
        jar=jar,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    )
    html = body.decode("utf-8", errors="replace")
    if looks_like_login_html(html, final_url):
        raise LoginRequired(login_message(final_url))

    wiki = resolve_wiki(opener, jar, info) if info["kind"] == "wiki" else {}
    doc_token = wiki.get("obj_token") or info["token"]
    info = dict(info)
    info["wiki"] = wiki

    merged = {
        "source_url": info["url"],
        "doc_token": doc_token,
        "wiki": wiki,
        "block_map": {},
        "block_sequence": [],
        "seen_sequence": set(),
        "mention_page_title": {},
        "external_mention_url": {},
        "meta_map": {},
        "page_count": 0,
        "title_hint": wiki.get("title") or "",
    }
    title_match = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    if title_match and not merged["title_hint"]:
        merged["title_hint"] = re.sub(r"\s+", " ", title_match.group(1)).strip()

    first = extract_client_vars(html)
    queue: list[tuple[str, str, str]] = []
    seen_requests: set[tuple[str, str, str]] = set()

    def enqueue(page: dict, kind: str, block_id: str) -> None:
        data = page["data"]
        cursors = []
        if data.get("has_more") and data.get("cursor"):
            cursors.append(data["cursor"])
        for cursor in data.get("next_cursors") or []:
            if cursor and cursor not in cursors:
                cursors.append(cursor)
        if kind == "skip":
            for cursor in cursors:
                queue.append(("skip", cursor, block_id))
            return
        for cursor in cursors:
            queue.append(("page", cursor, ""))
        for skip_id in data.get("skip_blocks") or []:
            queue.append(("skip", "", str(skip_id)))

    if first is not None:
        merge_page(merged, first)
        merged["page_count"] += 1
        enqueue(first, "page", "")
    else:
        queue.append(("page", "", ""))

    incomplete = False
    while queue and merged["page_count"] < MAX_PAGES:
        kind, cursor, block_id = queue.pop(0)
        key = (kind, cursor, block_id)
        if key in seen_requests:
            continue
        seen_requests.add(key)
        mode = 4 if kind == "skip" else 7
        try:
            page = fetch_client_page(
                opener,
                jar,
                info,
                doc_token,
                cursor=cursor,
                block_id=block_id,
                mode=mode,
            )
        except DocFetchError:
            if mode == 7 and not cursor and not block_id:
                page = fetch_client_page(
                    opener, jar, info, doc_token, cursor="", block_id="", mode=1
                )
            elif kind == "skip":
                merged.setdefault("warnings", []).append(f"表格块 {block_id} 没有补齐。")
                incomplete = True
                continue
            else:
                raise
        before = len(merged["block_map"])
        merge_page(merged, page)
        merged["page_count"] += 1
        grew = len(merged["block_map"]) > before
        data = page["data"]
        next_cursor = data.get("cursor") if data.get("has_more") else ""
        stuck = bool(cursor and not grew and data.get("has_more") and (not next_cursor or next_cursor == cursor))
        if stuck:
            merged.setdefault("warnings", []).append("分页游标没有前进，后面的块可能缺失。")
            incomplete = True
            continue
        enqueue(page, kind, block_id)
        if sleep_seconds:
            time.sleep(sleep_seconds)

    if queue:
        incomplete = True
        merged.setdefault("warnings", []).append("分页在安全上限处停下，后面的块没有继续拉。")
    if not merged["block_map"]:
        raise DocFetchError("接口没有返回正文。请确认这个账号能打开这篇文档。")
    merged["incomplete_fetch"] = incomplete
    merged.pop("seen_sequence")
    return merged


def attrib_pair(pool, number: int):
    if isinstance(pool, dict):
        return pool.get(str(number))
    if isinstance(pool, list) and 0 <= number < len(pool):
        return pool[number]
    return None


def utf16_len(text: str) -> int:
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def take_utf16(text: str, start: int, length: int) -> tuple[str, int]:
    units = 0
    chars = []
    taken = 0
    for char in text:
        size = 2 if ord(char) > 0xFFFF else 1
        if units < start:
            if units + size > start:
                break
            units += size
            continue
        if taken + size > length:
            break
        chars.append(char)
        taken += size
        units += size
        if taken == length:
            break
    return "".join(chars), units


def decode_link(value: str) -> str:
    if not value:
        return ""
    decoded = urllib.parse.unquote(str(value))
    match = re.search(r"https?://[^\s\"']+", decoded)
    return match.group(0) if match else decoded


def apply_inline_component(node: dict, raw: str) -> None:
    try:
        data = (json.loads(raw) or {}).get("data") or {}
    except (TypeError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    title = str(data.get("title") or data.get("name") or "").strip()
    url = decode_link(str(data.get("raw_url") or data.get("url") or data.get("link") or ""))
    if title:
        node["text"] = title
    if url and URL_RE.match(url):
        node["link"] = url


def make_node(text: str, numbers: list[int], pool) -> dict:
    node = {"text": text}
    for number in numbers:
        pair = attrib_pair(pool, number)
        if not isinstance(pair, (list, tuple)) or not pair:
            continue
        key = str(pair[0] or "").lower()
        value = pair[1] if len(pair) > 1 else ""
        if "bold" in key:
            node["bold"] = True
        elif "italic" in key:
            node["italic"] = True
        elif "strike" in key:
            node["strike"] = True
        elif "underline" in key:
            node["underline"] = True
        elif key == "code" or ("inline" in key and "code" in key):
            node["inline_code"] = True
        elif "equation" in key:
            node["equation"] = str(value or text)
        elif "inline-component" in key or "inline_component" in key:
            apply_inline_component(node, str(value))
        elif not re.search(r"(^|[-_])id$", key) and ("link" in key or "href" in key or "url" in key):
            url = decode_link(str(value))
            if url and URL_RE.match(url):
                node["link"] = url
    return node


def decode_line(text: str, attribs: str, pool) -> list[dict]:
    if not attribs:
        return [{"text": text}] if text else []
    nodes = []
    units = 0
    pending: list[int] = []
    for match in OP_RE.finditer(attribs):
        op = match.group(0)
        code, raw = op[0], op[1:]
        try:
            number = int(raw, 36)
        except ValueError:
            continue
        if code == "*":
            pending.append(number)
        elif code == "|":
            pending = [number]
        elif code in {"+", "="}:
            chunk, units = take_utf16(text, units, number)
            if chunk:
                nodes.append(make_node(chunk, pending, pool))
            pending = []
    rest, _units = take_utf16(text, units, max(utf16_len(text) - units, 0))
    if rest:
        nodes.append({"text": rest})
    return nodes


def text_lines(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        keys = sorted(value, key=lambda item: int(item) if str(item).isdigit() else str(item))
        return [str(value.get(key) or "") for key in keys]
    return []


def decode_text(text_data: dict) -> list[dict]:
    if not isinstance(text_data, dict):
        return []
    attributed = text_data.get("initialAttributedTexts") or {}
    pool = (text_data.get("apool") or {}).get("numToAttrib") or {}
    texts = text_lines(attributed.get("text"))
    attribs = text_lines(attributed.get("attribs"))
    nodes: list[dict] = []
    for index, text in enumerate(texts):
        if index:
            nodes.append({"text": "\n"})
        nodes.extend(decode_line(text, attribs[index] if index < len(attribs) else "", pool))
    return nodes


def render_inline(nodes: list[dict]) -> str:
    parts = []
    for node in nodes:
        text = str(node.get("text") or "")
        if text == "\n":
            parts.append("  \n")
            continue
        if node.get("equation"):
            parts.append(f"${str(node['equation']).strip()}$")
            continue
        if node.get("inline_code"):
            parts.append("`" + text.replace("`", "\\`") + "`")
            continue
        rendered = text
        if node.get("bold"):
            rendered = f"**{rendered}**"
        if node.get("italic"):
            rendered = f"*{rendered}*"
        if node.get("strike"):
            rendered = f"~~{rendered}~~"
        if node.get("link"):
            label = rendered or node["link"]
            rendered = f"[{label}]({node['link']})"
        parts.append(rendered)
    return "".join(parts)


def block_payload(block: dict) -> dict:
    data = dict(block.get("data") or {})
    snapshot = data.get("snapshot") if isinstance(data.get("snapshot"), dict) else {}
    if snapshot:
        if data.get("type") in {None, "", "fallback"} and snapshot.get("type"):
            merged = dict(snapshot)
            for key, value in data.items():
                if value not in (None, "", {}, []):
                    merged[key] = value
            merged["type"] = snapshot.get("type")
            data = merged
        else:
            for key in ("text", "language"):
                if not data.get(key) and snapshot.get(key):
                    data[key] = snapshot[key]
    return data


def block_text(block: dict) -> str:
    return render_inline(decode_text(block_payload(block).get("text") or {}))


def children_of(block_map: dict, block_id: str) -> list[str]:
    return list(block_payload(block_map.get(block_id) or {}).get("children") or [])


def fence(language: str, code: str) -> str:
    language = re.sub(r"[^0-9A-Za-z_+#.-]", "", language or "")
    marker = "```"
    while marker in code:
        marker += "`"
    return f"{marker}{language}\n{code}\n{marker}"


def cell_text(block_map: dict, block_id: str, image_names: Optional[dict] = None) -> str:
    image_names = image_names or {}
    parts = []
    seen: set[str] = set()

    def walk(current: str) -> None:
        if not current or current in seen or current not in block_map:
            return
        seen.add(current)
        block = block_map[current]
        data = block_payload(block)
        block_type = data.get("type") or "text"
        if block_type == "image":
            token, meta = file_info(data)
            alt = str(meta.get("name") or "图片").replace("[", "").replace("]", "")
            target = image_names.get(token) or (f"feishu-file:{token}" if token else "")
            if target:
                parts.append(f"![{alt}]({target})")
        elif block_type == "table":
            parts.append("[表格]")
            return
        elif block_type not in {"table_cell", "page"}:
            text = block_text(block)
            if text:
                parts.append(text)
        for child in data.get("children") or []:
            walk(str(child))

    walk(block_id)
    return " ".join(parts).replace("|", "\\|").replace("\n", " ").strip()


def iter_table_cell_ids(data: dict) -> list[str]:
    cells = data.get("cell_set") or {}
    found = []
    if isinstance(cells, dict):
        for cell in cells.values():
            if isinstance(cell, dict) and cell.get("block_id"):
                found.append(str(cell["block_id"]))
    return found


def render_table(block: dict, block_map: dict, image_names: Optional[dict] = None) -> list[str]:
    data = block_payload(block)
    rows = data.get("rows_id") or []
    columns = data.get("columns_id") or []
    cells = data.get("cell_set") or {}
    if rows and columns and isinstance(cells, dict):
        lines = []
        for index, row in enumerate(rows):
            values = []
            for column in columns:
                cell = cells.get(f"{row}{column}") or {}
                values.append(cell_text(block_map, str(cell.get("block_id") or ""), image_names))
            lines.append("| " + " | ".join(values) + " |")
            if index == 0:
                lines.append("| " + " | ".join(["---"] * len(columns)) + " |")
        return ["\n".join(lines)]

    child_ids = list(data.get("children") or [])
    column_count = data.get("column_size") or data.get("cols") or len(columns)
    if not child_ids or not column_count:
        return []
    column_count = int(column_count)
    lines = []
    for index in range(0, len(child_ids), column_count):
        values = [cell_text(block_map, child, image_names) for child in child_ids[index : index + column_count]]
        while len(values) < column_count:
            values.append("")
        row_index = index // column_count
        lines.append("| " + " | ".join(values) + " |")
        if row_index == 0:
            lines.append("| " + " | ".join(["---"] * column_count) + " |")
    return ["\n".join(lines)] if lines else []


def file_info(data: dict) -> tuple[str, dict]:
    for key in ("image", "file", "attachment"):
        value = data.get(key)
        if isinstance(value, dict) and value.get("token"):
            return str(value["token"]), value
    token = data.get("token") or data.get("file_token")
    return (str(token), data) if token else ("", {})


def quote_wrap(chunks: list[str]) -> list[str]:
    lines = []
    for chunk in chunks:
        for line in chunk.splitlines() or [""]:
            lines.append(f"> {line}" if line else ">")
    return ["\n".join(lines)] if lines else []


def render_document(document: dict, image_names: dict[str, str]) -> tuple[str, dict]:
    block_map = document["block_map"]
    placeholders = []
    missing = []
    visited: set[str] = set()
    type_counts: Counter[str] = Counter()

    def render_sequence(block_ids: list[str], depth: int) -> list[str]:
        groups: list[str] = []
        previous = None
        for block_id in block_ids:
            if block_id not in block_map:
                missing.append(block_id)
                continue
            block_type = block_payload(block_map[block_id]).get("type") or "text"
            rendered = render_block(block_id, depth)
            for group in rendered:
                if groups and block_type in LISTS and previous in LISTS:
                    groups[-1] += "\n" + group
                else:
                    groups.append(group)
            previous = block_type
        return groups

    def render_block(block_id: str, depth: int) -> list[str]:
        visited.add(block_id)
        block = block_map.get(block_id) or {}
        data = block_payload(block)
        block_type = data.get("type") or "text"
        type_counts[block_type] += 1
        child_ids = list(data.get("children") or [])
        text = block_text(block)

        if block_type == "page":
            return render_sequence(child_ids, depth)
        if block_type in HEADINGS:
            line = f"{'#' * HEADINGS[block_type]} {text}".rstrip()
            return [line] + render_sequence(child_ids, depth + 1)
        if block_type == "code":
            language = str(data.get("language") or "")
            return [fence(language, text)] + render_sequence(child_ids, depth)
        if block_type in LISTS:
            checked = data.get("done") or data.get("checked") or data.get("is_done")
            marker = {"bullet": "- ", "ordered": "1. ", "todo": "- [x] " if checked else "- [ ] "}[block_type]
            pad = "  " * depth
            lines = [pad + marker + text]
            for child in child_ids:
                lines.extend(render_block(child, depth + 1))
            return ["\n".join(line for line in lines if line is not None)] if lines else []
        if block_type in {"quote", "quote_container"}:
            own = [text] if text else []
            return quote_wrap(own + render_sequence(child_ids, depth))
        if block_type == "callout":
            return quote_wrap(([text] if text else []) + render_sequence(child_ids, depth))
        if block_type == "divider":
            return ["---"]
        if block_type == "table":
            for cell_id in iter_table_cell_ids(data):
                visited.add(cell_id)
                if cell_id not in block_map:
                    missing.append(cell_id)
            rendered = render_table(block, block_map, image_names)
            return rendered or ["> 表格没有单元格数据"]
        if block_type == "table_cell":
            return render_sequence(child_ids, depth) or ([text] if text else [])
        if block_type == "image":
            token, meta = file_info(data)
            alt = str(meta.get("name") or meta.get("caption") or "图片")
            alt = alt.replace("[", "\\[").replace("]", "\\]")
            if isinstance(meta.get("caption"), dict):
                alt = block_text({"data": meta["caption"]}) or alt
            saved = image_names.get(token)
            target = saved or (f"feishu-file:{token}" if token else "")
            line = f"![{alt}]({target})" if target else f"![{alt}]()"
            return [line]
        if block_type == "equation":
            equation = str(data.get("equation") or data.get("content") or text).strip()
            return [f"$$\n{equation}\n$$"] if equation else []
        if block_type in PLACEHOLDER_TYPES or block_type in {"file"}:
            token, meta = file_info(data)
            label = PLACEHOLDER_TYPES.get(block_type, block_type)
            name = str(meta.get("name") or meta.get("title") or "").strip()
            detail = " ".join(part for part in (label, name, f"token `{token}`" if token else "") if part)
            placeholders.append({"type": block_type, "token": token, "name": name})
            chunks = [f"> {detail}"]
            if text:
                chunks.append(text)
            chunks.extend(render_sequence(child_ids, depth))
            return chunks
        if text:
            return [text] + render_sequence(child_ids, depth + 1)
        return render_sequence(child_ids, depth)

    root = next(
        (
            block_id
            for block_id in document.get("block_sequence") or block_map
            if block_payload(block_map.get(block_id) or {}).get("type") == "page"
        ),
        None,
    )
    if root is None:
        root = next(iter(block_map), None)
    order = children_of(block_map, root) if root else list(document.get("block_sequence") or block_map)
    groups = render_sequence(order, 0)
    leftovers = []
    for block_id in document.get("block_sequence") or block_map:
        if block_id == root or block_id in visited:
            continue
        data = block_payload(block_map.get(block_id) or {})
        if data.get("type") == "table_cell":
            visited.add(block_id)
            continue
        parent = data.get("parent_id")
        if parent in (None, "", root) or parent not in block_map:
            leftovers.append(block_id)
    if leftovers:
        groups.extend(render_sequence(leftovers, 0))
    title = block_text(block_map[root]).strip() if root else ""
    if not title:
        title = (document.get("title_hint") or "").replace(" - 飞书云文档", "").strip()
    if title:
        first_heading = groups[0].splitlines()[0] if groups else ""
        if first_heading != f"# {title}":
            groups.insert(0, f"# {title}")
    missing_unique = list(dict.fromkeys(missing))
    body = "\n\n".join(group for group in groups if group).strip() + "\n"
    stats = {
        "title": title,
        "block_count": len(block_map),
        "type_counts": dict(sorted(type_counts.items())),
        "missing_children": missing_unique,
        "placeholders": placeholders,
    }
    return body, stats


def image_extension(content_type: str, body: bytes) -> str:
    if body.startswith(b"\x89PNG"):
        return ".png"
    if body.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if body.startswith(b"GIF8"):
        return ".gif"
    if body.startswith(b"RIFF") and b"WEBP" in body[:16]:
        return ".webp"
    guessed = mimetypes.guess_extension(content_type.split(";")[0].strip()) if content_type else None
    return guessed or ".img"


def looks_like_image(content_type: str, body: bytes) -> bool:
    if content_type.lower().startswith("image/"):
        return True
    return body.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")) or (
        body.startswith(b"RIFF") and b"WEBP" in body[:16]
    )


def download_images(opener, jar, info: dict, document: dict, assets_dir: Path) -> dict[str, str]:
    names: dict[str, str] = {}
    index = 1
    for block in document["block_map"].values():
        data = block_payload(block)
        if data.get("type") != "image":
            continue
        token, _meta = file_info(data)
        if not token or token in names:
            continue
        url = f"{info['origin']}/space/api/box/stream/download/preview/{urllib.parse.quote(token)}?preview_type=16"
        try:
            final_url, body, content_type = request(
                opener,
                url,
                referer=info["url"],
                jar=jar,
                accept="image/avif,image/webp,image/*,*/*;q=0.8",
            )
        except (LoginRequired, DocFetchError, urllib.error.URLError, TimeoutError):
            continue
        if is_login_url(final_url) or not looks_like_image(content_type, body) or len(body) > MAX_IMAGE_BYTES:
            continue
        assets_dir.mkdir(parents=True, exist_ok=True)
        filename = f"image-{index:03d}{image_extension(content_type, body)}"
        (assets_dir / filename).write_bytes(body)
        names[token] = f"assets/{filename}"
        index += 1
    return names


def write_output(document: dict, markdown: str, stats: dict, out_dir: Path, image_names: dict[str, str]) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    image_total = sum(
        1 for block in document["block_map"].values() if block_payload(block).get("type") == "image"
    )
    unavailable = []
    for block in document["block_map"].values():
        data = block_payload(block)
        if data.get("type") != "image":
            continue
        token, meta = file_info(data)
        if token and token not in image_names:
            unavailable.append({"token": token, "name": meta.get("name") or ""})
    incomplete = bool(document.get("incomplete_fetch") or stats["missing_children"])
    report = {
        "source_url": document["source_url"],
        "doc_token": document["doc_token"],
        "title": stats["title"],
        "block_count": stats["block_count"],
        "page_count": document["page_count"],
        "incomplete": incomplete,
        "missing_children": stats["missing_children"],
        "type_counts": stats["type_counts"],
        "images": {
            "total": image_total,
            "saved": len(image_names),
            "unavailable": unavailable,
        },
        "placeholders": stats["placeholders"],
        "warnings": document.get("warnings") or [],
        "files": {
            "markdown": str(out_dir / "document.md"),
            "blocks": str(out_dir / "blocks.json"),
        },
    }
    if incomplete:
        markdown = (
            "> 复刻还不完全：有的块没有拉下来。缺少的项写在 report.json 的 missing_children 和 warnings 里。\n\n"
            + markdown
        )
    (out_dir / "document.md").write_text(markdown, encoding="utf-8")
    serializable = {
        key: value
        for key, value in document.items()
        if key not in {"seen_sequence"}
    }
    (out_dir / "blocks.json").write_text(
        json.dumps(serializable, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report


def cdp_call(ws_url: str, method: str, params: Optional[dict] = None, timeout: float = 20.0) -> dict:
    try:
        import websocket
    except ImportError as error:
        raise DocFetchError("缺少 websocket-client，无法附着 Chrome。先安装：python3 -m pip install websocket-client") from error
    payload = {"id": 1, "method": method, "params": params or {}}
    socket = websocket.create_connection(ws_url, timeout=timeout)
    try:
        socket.send(json.dumps(payload))
        deadline = time.time() + timeout
        while time.time() < deadline:
            message = json.loads(socket.recv())
            if message.get("id") != 1:
                continue
            if "error" in message:
                raise DocFetchError(f"Chrome CDP 调用失败: {message['error']}")
            return message.get("result") or {}
    finally:
        socket.close()
    raise DocFetchError("Chrome CDP 没有返回结果。")


def load_cookie_jar_from_cdp(cdp_http: str, host: str, secure: bool) -> http.cookiejar.CookieJar:
    base = cdp_http.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/json/version", timeout=5) as response:
            version = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        raise DocFetchError(
            "连不上 Chrome 调试端口。请先在已登录飞书的 Chrome 上开启远程调试，例如 "
            "--remote-debugging-port=9222。"
        ) from error
    ws_url = version.get("webSocketDebuggerUrl")
    if not ws_url:
        raise DocFetchError("Chrome 调试端口没有 webSocketDebuggerUrl。")
    result = cdp_call(ws_url, "Storage.getCookies")
    cookies = result.get("cookies") or []
    jar = http.cookiejar.CookieJar(policy=PermissivePolicy())
    matched = 0
    for item in cookies:
        domain = str(item.get("domain") or "")
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not name:
            continue
        if host not in domain.lstrip(".") and domain.lstrip(".") not in host and "feishu" not in domain and "lark" not in domain:
            continue
        jar.set_cookie(
            _cookie(
                name,
                value,
                domain or host,
                bool(item.get("secure", secure)),
            )
        )
        matched += 1
    if matched == 0:
        raise LoginRequired(
            "Chrome 里还没有这篇文档可用的登录态。请先在该浏览器打开并登录飞书，再重试。"
        )
    return jar


def load_blocks_document(path: str) -> dict:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise DocFetchError(f"找不到 blocks 文件: {file_path}")
    try:
        document = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise DocFetchError("blocks JSON 解析失败。") from error
    if not isinstance(document, dict) or "block_map" not in document:
        raise DocFetchError("blocks JSON 里没有 block_map。")
    document.setdefault("block_sequence", list(document["block_map"]))
    document.setdefault("page_count", 1)
    document.setdefault("source_url", "")
    document.setdefault("doc_token", document.get("doc_id") or "")
    document.setdefault("incomplete_fetch", False)
    document.setdefault("warnings", [])
    return document


def replicate(
    url: str = "",
    out_dir: Path = Path("output"),
    cookie_file: str = "",
    cdp: str = "",
    from_blocks: str = "",
    sleep_seconds: float = 0.15,
) -> dict:
    if from_blocks:
        document = load_blocks_document(from_blocks)
        info = parse_doc_url(url or document.get("source_url") or "https://feishu.cn/docx/unknown")
        if not document.get("source_url"):
            document["source_url"] = info["url"]
        if not document.get("doc_token"):
            document["doc_token"] = info["token"]
        jar = http.cookiejar.CookieJar()
        if cdp:
            jar = load_cookie_jar_from_cdp(cdp, info["host"], info["secure"])
        elif cookie_file:
            jar = load_cookie_jar(cookie_file, info["host"], info["secure"])
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        image_names = download_images(opener, jar, info, document, out_dir / "assets") if list(jar) else {}
        markdown, stats = render_document(document, image_names)
        return write_output(document, markdown, stats, out_dir, image_names)

    if not url:
        raise DocFetchError("请提供文档链接，或使用 --from-blocks。")
    info = parse_doc_url(url)
    if cdp:
        jar = load_cookie_jar_from_cdp(cdp, info["host"], info["secure"])
    elif cookie_file:
        jar = load_cookie_jar(cookie_file, info["host"], info["secure"])
    else:
        jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    document = fetch_document(opener, jar, info, sleep_seconds)
    assets = out_dir / "assets"
    image_names = download_images(opener, jar, info, document, assets)
    markdown, stats = render_document(document, image_names)
    return write_output(document, markdown, stats, out_dir, image_names)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="把飞书新版文档复刻成本地 Markdown。")
    parser.add_argument("url", nargs="?", default="", help="docx 或 wiki 链接")
    parser.add_argument("--out", default="", help="输出目录，默认 output/<token>")
    parser.add_argument("--cookie-file", default=os.environ.get("FEISHU_COOKIE_FILE", ""))
    parser.add_argument("--cdp", default=os.environ.get("FEISHU_CDP", ""), help="已登录 Chrome 的调试地址，例如 http://127.0.0.1:9222")
    parser.add_argument("--from-blocks", default="", help="已有 blocks.json 时只做 Markdown 转换")
    parser.add_argument("--sleep", type=float, default=0.15, help="分页请求间隔秒数")
    args = parser.parse_args(argv)
    try:
        if not args.url and not args.from_blocks:
            raise DocFetchError("请提供文档链接，或使用 --from-blocks。")
        if args.from_blocks and not args.url:
            document = load_blocks_document(args.from_blocks)
            token = document.get("doc_token") or document.get("doc_id") or "document"
            out_dir = Path(args.out) if args.out else Path("output") / str(token)
        else:
            info = parse_doc_url(args.url)
            out_dir = Path(args.out) if args.out else Path("output") / info["token"]
        report = replicate(
            args.url,
            out_dir,
            cookie_file=args.cookie_file,
            cdp=args.cdp,
            from_blocks=args.from_blocks,
            sleep_seconds=args.sleep,
        )
    except LoginRequired as error:
        print(str(error), file=sys.stderr)
        return 2
    except DocFetchError as error:
        print(str(error), file=sys.stderr)
        return 1
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", error)
        print(f"网络请求失败: {reason}", file=sys.stderr)
        return 1
    print(
        f"已写入 {report['files']['markdown']}，共 {report['block_count']} 个块，"
        f"{'还有缺块' if report['incomplete'] else '块树完整'}。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
