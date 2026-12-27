"""A Jay that misbehaves, in a process of its own so that its sockets are not the test's.

`python misbehaving.py MODE [CERT KEY]` prints its port and serves 127.0.0.1; with a
certificate it speaks TLS. A `tunnel-` mode is a proxy that then plays the far end itself.
"""

import json
import socket
import ssl
import sys
import threading
import time


def drip(conn: socket.socket, byte: bytes = b"a") -> None:
    while True:
        conn.sendall(byte)
        time.sleep(0.02)


def read(conn: socket.socket) -> tuple[str, bytes]:
    """The request's path and body."""
    data = b""
    while b"\r\n\r\n" not in data:
        if not (more := conn.recv(65536)):
            raise OSError("closed")
        data += more
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.lower().split(b"\r\n")
    length = next((int(x.split(b":")[1]) for x in lines if x.startswith(b"content-length:")), 0)
    while len(body) < length:
        body += conn.recv(65536)
    return head.split()[1].decode(), body


def answer(path: str, raw: bytes) -> bytes:
    body = json.loads(raw)
    if path.endswith("/end"):
        said = {"run_id": path.split("/")[-2], "outcome": body["outcome"]}
    else:
        said = {"run_id": body["run_id"], "stopped": False}
    out = json.dumps(said).encode()
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(out), out)


def serve(conn: socket.socket, mode: str, context: ssl.SSLContext | None) -> None:
    try:
        if mode == "handshake":  # a TLS record that never arrives whole
            conn.recv(65536)
            conn.sendall(b"\x16\x03\x03\x40\x00")
            drip(conn, b"\x02")
        if mode.startswith("tunnel-"):
            read(conn)
            if mode == "tunnel-drip":
                conn.sendall(b"HTTP/1.1 200 OK\r\nX: ")
                drip(conn)
            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            mode = mode.removeprefix("tunnel-")
        if context:
            conn = context.wrap_socket(conn, server_side=True)
        if mode == "silent":  # takes what it is sent and never says a word
            while conn.recv(65536):
                pass
        path, body = read(conn)
        if mode == "ok":
            conn.sendall(answer(path, body))
        elif mode == "continue":
            while True:
                conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n" * 500)
        elif mode == "trailers":
            conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n")
            while True:
                conn.sendall(b"a: b\r\n" * 2000)
        elif mode == "drip-head":
            conn.sendall(b"HTTP/1.1 200 OK\r\nX: ")
            drip(conn)
        elif mode == "drip-body":
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n")
            drip(conn)
        elif mode == "drip-chunk":
            conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            drip(conn, b"0")
    except OSError:
        pass  # the client hung up
    finally:
        conn.close()


def main(mode: str, certificate: str | None = None, key: str | None = None) -> None:
    context = None
    if certificate:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
    server = socket.create_server(("127.0.0.1", 0), backlog=128)
    print(server.getsockname()[1], flush=True)
    while True:
        conn, _ = server.accept()
        threading.Thread(target=serve, args=(conn, mode, context), daemon=True).start()


if __name__ == "__main__":
    main(*sys.argv[1:])
