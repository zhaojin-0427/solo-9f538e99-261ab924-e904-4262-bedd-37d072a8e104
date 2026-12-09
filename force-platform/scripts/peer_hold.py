#!/usr/bin/env python3
"""陪测客户端：用原 Unix socket 行协议挂起一笔读数（与看板无关）。

直接连接仪表/共享入口 socket，发送 `HOLD <token>` 后保持连接占住一路
通道，直到控制目录出现 release-<token>（看板 /api/hold/release 或手动
touch）仪表才应答；收到应答后打印力值并退出。用于复现「两路被占满、
第三路点读被拒」的场景，也验证挂起请求放行后仍返回原表力值。

用法：
  python3 scripts/peer_hold.py --socket /var/run/force/entry.sock \
      --token peer-1 [--timeout 120]
"""
from __future__ import annotations

import argparse
import socket
import sys
import time


def main() -> int:
    p = argparse.ArgumentParser(description="陪测挂起客户端（原行协议）")
    p.add_argument("--socket", dest="socket_path", required=True,
                   help="仪表或共享入口 socket 路径")
    p.add_argument("--token", dest="token", required=True,
                   help="挂起编号（放行时写 release-<token> 文件）")
    p.add_argument("--timeout", type=float, default=120.0,
                   help="等待放行的最长秒数（须 ≤ 仪表 HOLD_MAX_SECONDS）")
    args = p.parse_args()

    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(args.timeout)
    started = time.monotonic()
    try:
        conn.connect(args.socket_path)
        conn.sendall(f"HOLD {args.token}\n".encode("ascii"))
    except OSError as exc:
        print(f"[peer] 建连/发送失败: {exc}", file=sys.stderr)
        return 1
    print(f"[peer] HOLD {args.token} 已发出（{args.socket_path}），"
          f"连接保持打开等待放行…", flush=True)

    data = b""
    try:
        while not data.endswith(b"\n"):
            chunk = conn.recv(256)
            if not chunk:
                print("[peer] 连接被仪表关闭", file=sys.stderr)
                return 1
            data += chunk
    except (OSError, socket.timeout) as exc:
        print(f"[peer] 等待放行失败: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    resp = data.decode("ascii", "replace").strip()
    elapsed = time.monotonic() - started
    print(f"[peer] 放行应答: {resp}（挂起 {elapsed:.2f}s）", flush=True)
    return 0 if resp.startswith("OK") else 2


if __name__ == "__main__":
    sys.exit(main())
