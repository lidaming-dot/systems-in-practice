"""七个工程示例的本地入口。直接运行以启动网页，list 和 demo 可供脚本调用。"""

import argparse
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import sys
import unittest
import webbrowser

if __name__ == "__main__":
    # 脚本运行时不在示例目录留下字节码。重定向到文件的 JSON 也使用 UTF-8。
    sys.dont_write_bytecode = True
    sys.stdout.reconfigure(encoding="utf-8")

from cases import lab, office, reader, reports, teaching, training, weather


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
MAX_BYTES = 8192
MAX_EVENTS = 64
SCENARIOS = {
    "teaching": teaching.scenario,
    "office": office.scenario,
    "lab": lab.scenario,
    "reader": reader.scenario,
    "training": training.scenario,
    "weather": weather.scenario,
    "reports": reports.scenario,
}
FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/paper.svg": ("paper.svg", "image/svg+xml"),
}
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


class Rejected(ValueError):
    """只向调用方返回已知的中文说明，不转述原始参数或异常。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def replay(payload: object) -> dict:
    """命令行和网页共享唯一的示例清单。事件是否可执行由各主题判断。"""
    if not isinstance(payload, dict) or set(payload) != {"id", "events"}:
        raise Rejected(400, "请只提供示例编号 id 和操作列表 events。")
    name, events = payload["id"], payload["events"]
    if not isinstance(name, str) or name not in SCENARIOS:
        raise Rejected(400, "请选择列表中的示例编号。")
    if not isinstance(events, list) or not all(isinstance(item, str) for item in events):
        raise Rejected(400, "操作列表必须由按钮编号字符串组成。")
    if len(events) > MAX_EVENTS:
        raise Rejected(400, f"每次演示最多 {MAX_EVENTS} 步，请重置后再试。")
    try:
        return SCENARIOS[name](events)
    except ValueError:
        raise Rejected(400, "操作顺序无效，请重置后按页面提供的按钮重试。") from None


def load_assets() -> dict[str, bytes]:
    """只在启动时读入四个固定文件。请求地址不参与拼接磁盘路径。"""
    directory = ROOT / "web"
    assets = {}
    for filename, _ in FILES.values():
        path = directory / filename
        if path.resolve(strict=True) != path or not path.is_file():
            raise OSError("页面资源应为普通文件")
        assets[filename] = path.read_bytes()
    return assets


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复字段")
    return result


class DemoServer(ThreadingHTTPServer):
    """仅用于本机演示。每次重放使用全新的状态，不保存用户会话。"""

    allow_reuse_address = False

    def __init__(self, port: int = 0, *, assets: Mapping[str, bytes] | None = None) -> None:
        files = load_assets() if assets is None else assets
        self.pages = {path: (files[name], mime) for path, (name, mime) in FILES.items()}
        super().__init__((HOST, port), DemoHandler)
        self.authority = HOST if self.server_port == 80 else f"{HOST}:{self.server_port}"
        self.origin = f"http://{self.authority}"

    def handle_error(self, request, client_address) -> None:
        # 浏览器中断连接时，不向终端记录请求、端口或调用栈。
        pass


class DemoHandler(BaseHTTPRequestHandler):
    server: DemoServer
    timeout = 5

    def log_message(self, format, *args) -> None:
        pass

    def _send(self, status: int, data: bytes, mime: str) -> None:
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        if status == 405:
            self.send_header("Allow", "POST" if self.path == "/api/demo" else "GET, HEAD")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        if status >= 400:
            # 有些客户端分开发送请求头和正文。拒绝请求时先结束写入，再给已在途的
            # 数据一次有上限的收尾机会，避免 Windows 直接复位连接丢掉错误消息。
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.1)
                self.connection.recv(MAX_BYTES)
            except OSError:
                pass

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

    def send_error(self, code: int, message=None, explain=None) -> None:
        """标准库解析失败或收到未知方法时也不返回含请求内容的默认 HTML。"""
        if code == 501:
            self._json(405, {"error": "此处不支持这种请求方式。"})
        else:
            self._json(code, {"error": "请求格式有误，请重新打开演示页。"})

    def _check_source(self) -> None:
        if self.headers.get_all("Host", []) != [self.server.authority]:
            raise Rejected(403, "请使用启动时显示的本机地址。")
        origins = self.headers.get_all("Origin", [])
        if (self.command == "POST" or origins) and origins != [self.server.origin]:
            raise Rejected(403, "请从本机演示页发起请求。")
        sites = self.headers.get_all("Sec-Fetch-Site", ["same-origin"])
        # 从终端或浏览器打开本地链接，首个顶层导航可能被标为跨站。
        # 只让它读取不带参数的公开目录页。资源与重放仍限定原有来源。
        top_level = (
            self.command == "GET" and self.path == "/" and not origins
            and self.headers.get_all("Sec-Fetch-Mode") == ["navigate"]
            and self.headers.get_all("Sec-Fetch-Dest") == ["document"]
            and sites in (["cross-site"], ["same-site"])
        )
        direct = sites == ["none"] and self.command != "POST"
        if sites != ["same-origin"] and not direct and not top_level:
            raise Rejected(403, "不接受来自其他站点的请求。")
        if "Transfer-Encoding" in self.headers or "Expect" in self.headers:
            raise Rejected(400, "请直接发送带有明确长度的请求。")

    def _read_json(self) -> object:
        types = self.headers.get_all("Content-Type", [])
        media = r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?'
        if (len(types) != 1 or not re.fullmatch(media, types[0], re.I | re.ASCII)
                or "Content-Encoding" in self.headers):
            raise Rejected(415, "请提交未压缩的 UTF-8 JSON 数据。")
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            raise Rejected(411, "请指定请求体的字节数。")
        if len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0]):
            raise Rejected(400, "请求长度格式有误。")
        size = lengths[0].lstrip("0")
        if not size:
            raise Rejected(400, "请提供操作数据。")
        if len(size) > len(str(MAX_BYTES)) or int(size) > MAX_BYTES:
            raise Rejected(413, f"请求体最多 {MAX_BYTES} 字节。")
        body = self.rfile.read(int(size))
        if len(body) != int(size):
            raise Rejected(400, "请求未接收完整，请重试。")
        try:
            return json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
        except (ValueError, RecursionError):
            raise Rejected(400, "请检查 JSON 编码、格式和重复字段。") from None

    def _dispatch(self) -> None:
        self._check_source()
        # 标准库会折叠开头的双斜线。这里仍按原始地址精确匹配。
        target = self.requestline.split()[1]
        if target == "/api/demo" and self.command == "POST":
            self._json(200, replay(self._read_json()))
        elif target in self.server.pages and self.command in ("GET", "HEAD"):
            if self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                raise Rejected(400, "读取页面时请勿发送请求体。")
            data, mime = self.server.pages[target]
            self._send(200, data, mime)
        elif target == "/api/demo" or target in self.server.pages:
            raise Rejected(405, "请用 GET 读取页面，用 POST 重放示例。")
        else:
            raise Rejected(404, "没有这个页面或接口。")

    def _serve(self) -> None:
        try:
            self._dispatch()
        except Rejected as error:
            self._json(error.status, {"error": str(error)})
        except TimeoutError:
            self._json(408, {"error": "等待数据超时，请重试。"})
        except ConnectionError:
            self.close_connection = True
        except Exception:
            self._json(500, {"error": "本次演示未完成，请重置后重试。"})

    do_GET = do_HEAD = do_POST = _serve


def serve(port: int, launch: bool) -> int:
    try:
        server = DemoServer(port)
    except OSError:
        print("启动失败，请确认四个网页文件齐全、端口可用，或省略 --port 重试。", file=sys.stderr)
        return 1
    with server:
        url = server.origin + "/"
        print(url, flush=True)
        print("演示仅在本机运行。按 Ctrl+C 结束。", flush=True)
        try:
            if launch:
                try:
                    opened = webbrowser.open(url)
                except (webbrowser.Error, OSError):
                    opened = False
                if not opened:
                    print("未能自动打开浏览器，请手动打开上方地址。", file=sys.stderr)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python run.py", description="不带命令时在本机随机端口启动演示页。",
        epilog="例如 python run.py demo office finance guest",
    )
    parser.add_argument("--port", type=int, help="指定本机端口，0 表示自动选择")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    parser.add_argument("command", nargs="?", choices=("list", "demo", "check"),
                        help="列出示例、重放操作或运行全部单元测试")
    parser.add_argument("steps", nargs=argparse.REMAINDER, help="示例编号和依次执行的按钮编号")
    args = parser.parse_args(argv)
    if args.command is None:
        port = args.port or 0
        if not 0 <= port <= 65535:
            parser.error("端口应在 0 到 65535 之间。")
        return serve(port, args.open)
    if args.open or args.port is not None or (args.steps and args.command != "demo"):
        parser.error("仅启动网页时可指定端口和打开浏览器，仅 demo 可附加示例操作。")
    if args.command == "check":
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
        return 0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1
    try:
        if args.command == "list":
            result = [{"id": key, "title": case([])["title"]} for key, case in SCENARIOS.items()]
        else:
            if not args.steps:
                raise Rejected(400, "请在 demo 后提供示例编号，可先运行 list 查看。")
            result = replay({"id": args.steps[0], "events": args.steps[1:]})
    except Rejected as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
