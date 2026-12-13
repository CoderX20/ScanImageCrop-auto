import base64
import hashlib
import io
import json
import os
import secrets
import socket
import subprocess
import time
from http.client import HTTPConnection, HTTPException


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Server:
    def __init__(self, root, cfg):
        self.cfg = cfg
        self.active_socket = None
        v = cfg["vlm"]
        if v["backend"] != "llama.cpp" or v["device"] != "cuda:0":
            raise ValueError("仅支持本地 llama.cpp、cuda:0")
        folder = root / v["model_dir"]
        self.model = folder / v["model"]
        self.proj = folder / v["mmproj"]
        self.exe = root / "runtime/llama/llama-server.exe"
        self.identity = {p.name: digest(p) for p in (self.model, self.proj, self.exe)}
        self.log = root / "logs" / time.strftime("llama-%Y%m%d.log")
        self.log.parent.mkdir(exist_ok=True)
        self.key = secrets.token_hex(32)

    def request(self, path, body=None, timeout=2):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body).encode(),
                {"Authorization": "Bearer " + self.key, "Content-Type": "application/json"},
            )
            if body is not None:
                self.active_socket = conn.sock
            response = conn.getresponse()
            result = json.loads(response.read())
            if response.status != 200:
                raise RuntimeError(f"本地 VLM HTTP {response.status}")
            return result
        except (HTTPException, json.JSONDecodeError, UnicodeError) as exc:
            raise RuntimeError("本地 VLM 响应传输失败") from exc
        finally:
            self.active_socket = None
            conn.close()

    def interrupt(self):
        # Only interrupt the current localhost request. Keep the loaded model alive.
        sock = self.active_socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def __enter__(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        cmd = [
            self.exe,
            "-m",
            self.model,
            "--mmproj",
            self.proj,
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--offline",
            "--no-ui",
            "-ngl",
            "all",
            "--device",
            "CUDA0",
            "-c",
            "8192",
            "-np",
            "1",
            "--no-warmup",
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith("LLAMA_ARG_")}
        env.update(LLAMA_API_KEY=self.key, CUDA_VISIBLE_DEVICES="0")
        with self.log.open("ab") as log:
            self.proc = subprocess.Popen(
                cmd,
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        try:
            deadline = time.monotonic() + self.cfg["batch"]["startup_timeout_sec"]
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"llama-server failed, see {self.log}")
                try:
                    self.request("/health")
                    self.identity.update(
                        backend="llama.cpp", version=self.request("/props").get("build_info", "unknown")
                    )
                    return self
                except (OSError, RuntimeError):
                    time.sleep(0.2)
            raise TimeoutError("model startup timeout")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()

    def __exit__(self, *args):
        self.close()

    def infer(self, preview, system_prompt):
        buf = io.BytesIO()
        preview.save(buf, format="PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        content = [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": "按系统要求分析此图，返回唯一 JSON 对象"},
        ]
        body = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "temperature": 0,
            "max_tokens": self.cfg["vlm"]["max_new_tokens"],
            "cache_prompt": False,
        }
        return self.request("/v1/chat/completions", body, self.cfg["batch"]["timeout_sec"])
