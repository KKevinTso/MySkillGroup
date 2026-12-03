#!/usr/bin/env python3
import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import replicate_feishu_docx as replica  # noqa: E402


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8ffff3f0005fe02fea0a7ca210000000049454e44ae426082"
)
SECRET = "SUPER_SECRET_COOKIE_VALUE"


def text_block(block_id: str, block_type: str, text: str, parent: str, **extra) -> dict:
    data = {
        "type": block_type,
        "parent_id": parent,
        "children": extra.pop("children", []),
        "text": {"initialAttributedTexts": {"text": {"0": text}, "attribs": {"0": ""}}},
    }
    data.update(extra)
    return {"id": block_id, "data": data}


class FeishuApp:
    def __init__(self):
        self.requests = []

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        parsed = urlparse(handler.path)
        cookie = handler.headers.get("Cookie", "")
        self.requests.append((parsed.path, parse_qs(parsed.query), cookie))
        if parsed.path.startswith("/accounts/page/login"):
            return self._html(handler, "<html>suite-passport login</html>")
        if "session=ok" not in cookie:
            handler.send_response(302)
            handler.send_header("Location", "/accounts/page/login")
            handler.end_headers()
            return
        if parsed.path.startswith("/space/api/wiki/v2/tree/get_node/"):
            return self._json(
                handler,
                {
                    "code": 0,
                    "data": {
                        "node": {
                            "obj_token": "DOC_FROM_WIKI",
                            "obj_type": "docx",
                            "space_id": "SPACE1",
                            "title": "知识库标题",
                        }
                    },
                },
            )
        if parsed.path.startswith("/space/api/box/stream/download/preview/"):
            handler.send_response(200)
            handler.send_header("Content-Type", "image/png")
            handler.send_header("Content-Length", str(len(PNG)))
            handler.end_headers()
            handler.wfile.write(PNG)
            return
        if parsed.path.startswith("/space/api/docx/pages/client_vars"):
            return self._json(handler, self._client_vars(parse_qs(parsed.query)))
        if parsed.path.startswith("/docx/") or parsed.path.startswith("/wiki/"):
            page = self._page("page", ["h1", "rich", "item", "code", "sheet1"])
            html = (
                "<html><title>示例标题 - 飞书云文档</title><script>"
                "window.DATA = Object.assign({}, window.DATA, { clientVars: Object("
                + json.dumps(page, ensure_ascii=False)
                + ") })</script></html>"
            )
            return self._html(handler, html)
        handler.send_response(404)
        handler.end_headers()

    def _page(self, root: str, children: list[str]) -> dict:
        block_map = {
            root: {
                "id": root,
                "data": {
                    "type": "page",
                    "children": children,
                    "text": {
                        "initialAttributedTexts": {"text": {"0": "复刻标题"}, "attribs": {"0": ""}}
                    },
                },
            },
            "h1": text_block("h1", "heading1", "第一节", root),
            "rich": {
                "id": "rich",
                "data": {
                    "type": "text",
                    "parent_id": root,
                    "children": [],
                    "text": {
                        "initialAttributedTexts": {
                            "text": {"0": "A😀B你好世界"},
                            "attribs": {"0": "*0+1+2*1+1*2+2*3+2"},
                        },
                        "apool": {
                            "numToAttrib": {
                                "0": ["bold", "true"],
                                "1": ["italic", "true"],
                                "2": ["bold", "true"],
                                "3": ["link", "https://example.com/doc"],
                            }
                        },
                    },
                },
            },
            "item": text_block("item", "bullet", "父项", root, children=["sub"]),
            "sub": text_block("sub", "bullet", "子项", "item"),
            "code": {
                "id": "code",
                "data": {
                    "type": "fallback",
                    "parent_id": root,
                    "children": [],
                    "snapshot": {
                        "type": "code",
                        "language": "python",
                        "text": {
                            "initialAttributedTexts": {
                                "text": {"0": "print('hi')"},
                                "attribs": {"0": ""},
                            }
                        },
                    },
                },
            },
            "sheet1": {
                "id": "sheet1",
                "data": {"type": "sheet", "parent_id": root, "token": "sht123", "children": []},
            },
        }
        return {
            "code": 0,
            "message": "success",
            "data": {
                "block_map": block_map,
                "block_sequence": list(block_map),
                "cursor": "c1",
                "has_more": True,
                "skip_blocks": ["table1"],
                "type": "CLIENT_VARS",
            },
        }

    def _client_vars(self, query: dict) -> dict:
        block_id = (query.get("block_id") or [""])[0]
        cursor = (query.get("cursor") or [""])[0]
        mode = (query.get("mode") or [""])[0]
        if block_id == "table1" and mode == "4":
            block_map = {
                "table1": {
                    "id": "table1",
                    "data": {
                        "type": "table",
                        "parent_id": "page",
                        "rows_id": ["r1", "r2"],
                        "columns_id": ["c1", "c2"],
                        "cell_set": {
                            "r1c1": {"block_id": "cell11"},
                            "r1c2": {"block_id": "cell12"},
                            "r2c1": {"block_id": "cell21"},
                            "r2c2": {"block_id": "cell22"},
                        },
                        "children": [],
                    },
                },
                "cell11": text_block("cell11", "table_cell", "", "table1", children=["t11"]),
                "t11": text_block("t11", "text", "姓名", "cell11"),
                "cell12": text_block("cell12", "table_cell", "", "table1", children=["t12"]),
                "t12": text_block("t12", "text", "城市", "cell12"),
                "cell21": text_block("cell21", "table_cell", "", "table1", children=["t21"]),
                "t21": text_block("t21", "text", "甲", "cell21"),
                "cell22": text_block("cell22", "table_cell", "", "table1", children=["t22", "cellimg"]),
                "t22": text_block("t22", "text", "北京", "cell22"),
                "cellimg": {
                    "id": "cellimg",
                    "data": {
                        "type": "image",
                        "parent_id": "cell22",
                        "image": {"token": "img-cell", "name": "单元格图.png"},
                        "children": [],
                    },
                },
            }
            return {
                "code": 0,
                "data": {"block_map": block_map, "block_sequence": list(block_map), "has_more": False},
            }
        if cursor == "c1":
            block_map = {
                "tail": text_block("tail", "text", "第二页正文", "page"),
                "todo": text_block("todo", "todo", "待办", "page", done=True),
                "image1": {
                    "id": "image1",
                    "data": {
                        "type": "image",
                        "parent_id": "page",
                        "image": {"token": "img1", "name": "图.png"},
                        "children": [],
                    },
                },
            }
            return {
                "code": 0,
                "data": {
                    "block_map": block_map,
                    "block_sequence": ["tail", "todo", "image1", "table1"],
                    "has_more": True,
                    "cursor": "c-end",
                },
            }
        if cursor == "c-end":
            return {
                "code": 0,
                "data": {
                    "block_map": {"tail": text_block("tail", "text", "第二页正文", "page")},
                    "block_sequence": ["tail"],
                    "has_more": False,
                    "cursor": "c-end",
                },
            }
        return {"code": 9, "message": "unexpected"}

    def _json(self, handler, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def _html(self, handler, html: str) -> None:
        raw = html.encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)


class ReplicateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FeishuApp()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                cls.app.handle(self)

            def log_message(self, fmt, *args):
                return

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        host, port = cls.server.server_address
        cls.origin = f"http://{host}:{port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_parse_example_url(self):
        info = replica.parse_doc_url(
            "https://horizonrobotics.feishu.cn/docx/KBJbdL4GIopB4JxAwm4cYuCqnKf?from=from_copylink"
        )
        self.assertEqual(info["token"], "KBJbdL4GIopB4JxAwm4cYuCqnKf")
        self.assertEqual(info["kind"], "docx")
        self.assertEqual(info["host"], "horizonrobotics.feishu.cn")
        self.assertTrue(info["secure"])

    def test_from_blocks_skips_network(self):
        out = Path(self.id().replace(".", "_") + "-from-blocks")
        blocks = out / "blocks.json"
        out.mkdir(parents=True, exist_ok=True)
        payload = {
            "source_url": f"{self.origin}/docx/FROM_BLOCKS",
            "doc_token": "FROM_BLOCKS",
            "page_count": 1,
            "incomplete_fetch": False,
            "block_map": {
                "page": {
                    "id": "page",
                    "data": {
                        "type": "page",
                        "children": ["h1"],
                        "text": {
                            "initialAttributedTexts": {"text": {"0": "离线标题"}, "attribs": {"0": ""}}
                        },
                    },
                },
                "h1": text_block("h1", "heading1", "离线章节", "page"),
            },
            "block_sequence": ["page", "h1"],
        }
        blocks.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            report = replica.replicate(from_blocks=str(blocks), out_dir=out)
            markdown = (out / "document.md").read_text(encoding="utf-8")
            self.assertIn("# 离线标题", markdown)
            self.assertIn("# 离线章节", markdown)
            self.assertFalse(report["incomplete"])
        finally:
            if out.exists():
                for path in sorted(out.rglob("*"), reverse=True):
                    if path.is_file():
                        path.unlink()
                    else:
                        path.rmdir()

    def test_inline_utf16_and_link(self):
        nodes = replica.decode_text(
            {
                "initialAttributedTexts": {
                    "text": {"0": "A😀B"},
                    "attribs": {"0": "*0+1+2*1+1"},
                },
                "apool": {"numToAttrib": {"0": ["bold", "true"], "1": ["italic", "true"]}},
            }
        )
        self.assertEqual(replica.render_inline(nodes), "**A**😀*B*")

    def test_login_exit_code_hides_cookie(self):
        cookie = Path(self.id().replace(".", "_") + ".cookie")
        cookie.write_text(f"session={SECRET}\n", encoding="utf-8")
        out = Path(self.id().replace(".", "_") + "-out")
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_DIR / "replicate_feishu_docx.py"),
                    f"{self.origin}/docx/NEED_LOGIN",
                    "--cookie-file",
                    str(cookie),
                    "--out",
                    str(out),
                    "--sleep",
                    "0",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            # 带了无法通过校验的 cookie 值时仍会跳登录。上面的服务只认 session=ok。
            self.assertEqual(completed.returncode, 2, completed.stderr)
            self.assertNotIn(SECRET, completed.stderr)
            self.assertNotIn(SECRET, completed.stdout)
            self.assertIn("不要把 Cookie 贴到对话里", completed.stderr)
        finally:
            cookie.unlink(missing_ok=True)
            if out.exists():
                for path in sorted(out.rglob("*"), reverse=True):
                    path.unlink()
                out.rmdir()

    def test_replicate_pages_table_code_and_image(self):
        out = Path(self.id().replace(".", "_") + "-out")
        cookie = Path(self.id().replace(".", "_") + ".cookie")
        cookie.write_text("session=ok\n", encoding="utf-8")
        try:
            report = replica.replicate(
                f"{self.origin}/wiki/WIKI1",
                out,
                cookie_file=str(cookie),
                sleep_seconds=0,
            )
            markdown = (out / "document.md").read_text(encoding="utf-8")
            self.assertIn("# 复刻标题", markdown)
            self.assertIn("# 第一节", markdown)
            self.assertIn("**A**😀*B***你好**[世界](https://example.com/doc)", markdown)
            self.assertIn("- 父项\n  - 子项", markdown)
            self.assertIn("```python\nprint('hi')\n```", markdown)
            self.assertIn("| 姓名 | 城市 |", markdown)
            self.assertIn("| 甲 | 北京 ![单元格图.png](assets/", markdown)
            self.assertNotIn("复刻还不完全", markdown)
            self.assertIn("- [x] 待办", markdown)
            self.assertIn("第二页正文", markdown)
            self.assertIn("内嵌电子表格", markdown)
            self.assertIn("](assets/image-001.png)", markdown)
            self.assertTrue((out / "assets" / "image-001.png").is_file())
            self.assertFalse(report["incomplete"])
            self.assertEqual(report["missing_children"], [])
            self.assertGreaterEqual(report["page_count"], 3)
            paths = [item[0] for item in self.app.requests]
            self.assertTrue(any(path.startswith("/space/api/wiki/v2/tree/get_node/") for path in paths))
            queries = [item[1] for item in self.app.requests if "client_vars" in item[0]]
            self.assertTrue(any(query.get("cursor") == ["c1"] for query in queries))
            self.assertTrue(
                any(query.get("block_id") == ["table1"] and query.get("mode") == ["4"] for query in queries)
            )
            blocks = (out / "blocks.json").read_text(encoding="utf-8")
            self.assertNotIn(SECRET, markdown)
            self.assertNotIn(SECRET, blocks)
        finally:
            cookie.unlink(missing_ok=True)
            if out.exists():
                for path in sorted(out.rglob("*"), reverse=True):
                    if path.is_file():
                        path.unlink()
                    else:
                        path.rmdir()


if __name__ == "__main__":
    unittest.main()
