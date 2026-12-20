"""插话：任务执行期间读取终端输入，在步骤之间注入为新的用户消息。

只做最简的一档：不打断正在进行的模型请求/工具调用，整行输入放进队列，
由主循环在下一步开始前取走；正在流式输出的那一步仍用 Ctrl+C 打断。
"""
from __future__ import annotations

import os
import queue
import select
import sys
import threading


class Interjector:
    """后台线程按行读取 stdin，供主循环在步骤之间取用。"""

    def __init__(self, stream=None):
        self._stream = stream if stream is not None else sys.stdin
        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._thread = None

    def supported(self) -> bool:
        """只在交互式终端启用；管道/重定向时不能和主输入混读。"""
        try:
            if not self._stream.isatty():
                return False
            return isinstance(self._stream.fileno(), int)
        except Exception:
            return False

    def start(self) -> None:
        if self._thread is not None or not self.supported():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="acat-interject", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        thread = self._thread
        self._thread = None
        self._stop.set()
        if thread is not None:
            thread.join(timeout=0.5)

    def take(self) -> list[str]:
        """取出目前已收到的所有插话，不阻塞。"""
        items = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items

    def _loop(self) -> None:
        # 用 select + os.read 而不是 readline：select 超时可及时响应 stop，
        # 避免 Ctrl+C 后后台线程还卡在 readline 上和 prompt_toolkit 抢输入。
        # 终端是规范模式，select 可读即表示已有一整行可读。
        try:
            fd = self._stream.fileno()
        except Exception:
            return
        buf = b""
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.1)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                chunk = os.read(fd, 1024)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    self._queue.put(text)
        if buf.strip():
            self._queue.put(buf.decode("utf-8", "replace").strip())
