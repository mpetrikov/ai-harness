"""Run the deterministic provider beside native OpenCode in private loopback."""

import ctypes
import errno
import http.client
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path


def trace(**fields):
    print("fake-provider " + json.dumps(fields, sort_keys=True), file=sys.stderr, flush=True)


def refuse(call, *codes):
    try:
        call()
    except OSError as exc:
        if exc.errno in codes:
            return
        raise
    raise RuntimeError("Unexpected access outside the fake provider endpoint")


def verify_network(host_port, host_gateway):
    interfaces = Path("/proc/net/dev").read_text().splitlines()[2:]
    assert [line.split(":")[0].strip() for line in interfaces] == ["lo"]
    assert len(Path("/proc/net/route").read_text().splitlines()) == 1
    with socket.socket() as client:
        refuse(lambda: client.connect(("192.0.2.2", 443)), errno.ENETUNREACH)
        if host_gateway:
            refuse(lambda: client.connect((host_gateway, host_port)), errno.ENETUNREACH)
        refuse(lambda: client.connect(("127.0.0.1", host_port)), errno.ECONNREFUSED)
    with socket.socket(socket.AF_INET6) as client:
        refuse(lambda: client.connect(("2001:db8::2", 443)), errno.ENETUNREACH)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        refuse(lambda: client.sendto(b"synthetic", ("192.0.2.53", 53)), errno.ENETUNREACH)
    for family in (socket.AF_VSOCK, socket.AF_PACKET, socket.AF_NETLINK):
        refuse(lambda: socket.socket(family), errno.EAFNOSUPPORT)
        refuse(lambda: socket.socketpair(family), errno.EAFNOSUPPORT)
    libc = ctypes.CDLL(None, use_errno=True)
    for syscall in (425, 426, 427):
        assert libc.syscall(syscall, -1, 0, 0, 0, 0, 0) == -1
        assert ctypes.get_errno() == errno.EAFNOSUPPORT
    assert not any(Path(path).exists() for path in ("/mnt/c", "/mnt/wsl", "/usr/lib/wsl", "/etc/resolv.conf"))
    trace(network="verified", gateway=bool(host_gateway))


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, message):
        self.send_body(status, "application/json", json.dumps({"error": {"message": message}}).encode())

    def stream(self, model, *chunks):
        events = []
        for delta, finish in chunks:
            value = {"id": "fixture", "object": "chat.completion.chunk", "created": 0, "model": model,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            events.append(f"data: {json.dumps(value)}\n\n")
        events.append("data: [DONE]\n\n")
        self.send_body(200, "text/event-stream", "".join(events).encode())

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 128 * 1024:
            self.error(400, "invalid fixture request size")
            return
        body = json.loads(self.rfile.read(size))
        scenario = self.server.scenario
        fixture = self.server.fixture
        if self.path == "/oauth/token" and scenario == "refresh":
            valid = body == {"grant_type": "refresh_token", "refresh_token": fixture["refresh"]}
            trace(endpoint="refresh", authenticated=valid)
            if valid:
                self.send_body(200, "application/json", json.dumps({"access_token": fixture["key"]}).encode())
            else:
                self.error(401, "fixture refresh rejected")
            return
        if self.path != "/v1/chat/completions":
            self.error(404, "endpoint outside fixture contract")
            return
        model = body.get("model")
        valid = self.headers.get("Authorization") == f"Bearer {fixture['key']}"
        messages = body.get("messages", [])
        trace(endpoint="chat", model=model, authenticated=valid,
              role=any("offline-author system marker" in json.dumps(message) for message in messages
                       if message.get("role") == "system"),
              tools=sorted(tool["function"]["name"] for tool in body.get("tools", [])),
              followup=any(message.get("role") == "tool" for message in messages))
        if not valid:
            self.error(401, "fixture authentication rejected")
        elif model == "title":
            self.stream(model, ({"role": "assistant", "content": "Fixture title"}, None), ({}, "stop"))
        elif model != "author" or body.get("stream") is not True:
            self.error(400, "unexpected fixture model or streaming mode")
        elif scenario == "malformed":
            self.send_body(200, "text/event-stream", b"data: {malformed}\n\ndata: [DONE]\n\n")
        elif scenario == "hang":
            threading.Event().wait()
        elif scenario == "crash":
            os.kill(self.server.worker.pid, signal.SIGKILL)
        elif any(message.get("role") == "tool" for message in messages) or not fixture["outputs"]:
            self.stream(model, ({"role": "assistant", "content": "Fixture complete"}, None), ({}, "stop"))
        else:
            calls = [
                {"index": index, "id": f"fixture-call-{index}", "type": "function", "function": {
                    "name": "write", "arguments": json.dumps({"filePath": path, "content": content}),
                }}
                for index, (path, content) in enumerate(fixture["outputs"].items())
            ]
            self.stream(model, ({"role": "assistant", "tool_calls": calls}, None), ({}, "tool_calls"))


def refresh(port, token):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("POST", "/oauth/token",
                           json.dumps({"grant_type": "refresh_token", "refresh_token": token}))
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("Synthetic token refresh failed")
        return json.load(response)["access_token"]
    finally:
        connection.close()


def main():
    port, command = int(sys.argv[1]), sys.argv[2:]
    fixture = json.loads(Path("/inputs/fixture.json").read_bytes())
    scenario = fixture["scenario"]
    if "host_port" in fixture:
        verify_network(fixture["host_port"], fixture.get("host_gateway"))
    if "original" in fixture:
        assert Path("/inputs/originals/original/0/input").read_text() == fixture["original"]
    access_token = fixture["wrong_key"] if scenario in {"reject", "refresh"} else fixture["key"]
    env = dict(os.environ, HARNESS_FAKE_KEY=access_token)
    if scenario == "unavailable":
        return subprocess.run(command, env=env, close_fds=True).returncode
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), Provider) as server:
        server.fixture, server.scenario = fixture, scenario
        ready = threading.Event()

        def serve():
            ready.wait()
            server.serve_forever(poll_interval=0.02)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            if command[1] == "run" and scenario == "refresh":
                ready.set()
                renewed = refresh(port, fixture["refresh"])
                if renewed == access_token:
                    raise RuntimeError("Synthetic refresh returned the expired access token")
                env["HARNESS_FAKE_KEY"] = renewed
            with subprocess.Popen(command, env=env, close_fds=True) as worker:
                server.worker = worker
                ready.set()
                return worker.wait()
        finally:
            ready.set()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    status = main()
    sys.exit(128 - status if status < 0 else status)
