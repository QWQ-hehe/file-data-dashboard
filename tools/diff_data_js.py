# -*- coding: utf-8 -*-
"""比较两份 data.js 的看板数据是否等价。

用法：
    python tools/diff_data_js.py <before.js> <after.js> [--max 20]

只解析 `window.DASHBOARD = {...};` 的 JSON 部分，文件头注释里的生成时间不参与比较；
JSON 内的 `generatedAt` 默认忽略。返回码：0 等价，1 有差异，2 文件无法解析。
"""
import argparse
import json
import sys
from pathlib import Path

# 易变字段：每次生成都会变，不参与等价性判定
IGNORE_KEYS = {"generatedAt"}


def load(path):
    text = Path(path).read_text(encoding="utf-8")
    marker = "window.DASHBOARD = "
    if marker not in text:
        raise ValueError(f"不是看板数据文件（缺少 {marker.strip()}）：{path}")
    body = text.split(marker, 1)[1].strip()
    if body.endswith(";"):
        body = body[:-1]
    return json.loads(body)


def walk(a, b, path, out, limit):
    if len(out) >= limit:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key in IGNORE_KEYS:
                continue
            if key not in a:
                out.append((path + "/" + key, "仅 after 有"))
            elif key not in b:
                out.append((path + "/" + key, "仅 before 有"))
            else:
                walk(a[key], b[key], path + "/" + key, out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append((path, f"长度 {len(a)} → {len(b)}"))
        for i in range(min(len(a), len(b))):
            walk(a[i], b[i], f"{path}[{i}]", out, limit)
    elif a != b:
        out.append((path, f"{a!r} → {b!r}"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--max", type=int, default=20)
    args = ap.parse_args()
    try:
        before, after = load(args.before), load(args.after)
    except Exception as exc:
        print(f"无法解析：{exc}")
        return 2
    diffs = []
    walk(before, after, "", diffs, args.max + 1)
    if not diffs:
        print("等价：0 处差异（已忽略 generatedAt 与文件头生成时间）")
        return 0
    print(f"发现差异（最多显示 {args.max} 处）：")
    for path, detail in diffs[: args.max]:
        print(f"  {path or '/'}: {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
