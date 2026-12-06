"""Tempel ft() ke semua pengiriman pesan Telegram di bot.py — kecuali isi say().

Cara pakai: python3 footer_transform.py [path/bot.py]
Idempoten: argumen yang sudah dibungkus ft( dilewati.
"""
import ast
import sys

PATH = sys.argv[1] if len(sys.argv) > 1 else "bot.py"
src = open(PATH, "rb").read()
tree = ast.parse(src)

TARGET_ATTRS = {"edit_message_text", "edit_message_caption", "send_message",
                "send_photo", "send_video", "reply_text"}


def _off(lineno: int, col: int, lines: list[bytes]) -> int:
    return sum(len(l) + 1 for l in lines[:lineno - 1]) + col


class V(ast.NodeVisitor):
    def __init__(self):
        self.stack: list[str] = []
        self.hits: list[tuple[int, int, str]] = []

    def generic_visit(self, node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.stack.append(node.name)
            super().generic_visit(node)
            self.stack.pop()
        else:
            super().generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in TARGET_ATTRS:
            if "say" not in self.stack:
                arg = None
                if f.attr in ("edit_message_text", "reply_text"):
                    if node.args:
                        arg = node.args[0]
                elif f.attr == "edit_message_caption":
                    if node.args:
                        arg = node.args[0]
                    else:
                        for kw in node.keywords:
                            if kw.arg == "caption":
                                arg = kw.value
                elif f.attr == "send_message":
                    if len(node.args) >= 2:
                        arg = node.args[1]
                elif f.attr in ("send_photo", "send_video"):
                    for kw in node.keywords:
                        if kw.arg == "caption":
                            arg = kw.value
                if arg is not None:
                    lines = src.split(b"\n")
                    a = _off(arg.lineno, arg.col_offset, lines)
                    b = _off(arg.end_lineno, arg.end_col_offset, lines)
                    if src[a:a + 3] != b"ft(":
                        self.hits.append((a, b, self.stack[-1] if self.stack else "?"))
        self.generic_visit(node)


v = V()
v.visit(tree)
print(f"ditemukan {len(v.hits)} titik")
out = src
for a, b, fn in sorted(v.hits, reverse=True):
    out = out[:a] + b"ft(" + out[a:b] + b")" + out[b:]
open(PATH, "wb").write(out)
print("OK — footer ditempel")
