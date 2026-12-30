"""An impostor with its own certificate must never be sent the password."""
import imaplib
import socket
import ssl
import subprocess
import threading

import pytest

from mini_terminal import config, mail


@pytest.fixture
def impostor(tmp_path, monkeypatch):
    """A server on this Mac that answers as Gmail, and records whatever gets past the handshake."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", key,
                    "-out", cert, "-subj", "/CN=imap.gmail.com", "-addext",
                    "subjectAltName=DNS:imap.gmail.com,DNS:smtp.gmail.com"], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    listener, received = socket.create_server(("127.0.0.1", 0)), []

    def serve():
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            try:
                with context.wrap_socket(client, server_side=True) as s:
                    s.settimeout(2)
                    s.sendall(b"* OK Gimap ready\r\n")
                    while line := s.recv(1000):
                        received.append(line)
                        ok = b"NO" if b"LOGIN" in line else b"OK"
                        s.sendall(b"* CAPABILITY IMAP4REV1\r\n" + line.split()[0] + b" " + ok + b" done\r\n")
            except OSError:
                pass
    threading.Thread(target=serve, daemon=True).start()
    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection",
                        lambda address, *a, **k: connect(listener.getsockname(), *a, **k))
    monkeypatch.setattr(config, "secret", lambda *a: "s3cret")
    yield received
    listener.close()


def test_impostor_gets_no_password(impostor):
    for attempt in (lambda: mail.check_login("me@example.com", "s3cret"),
                    lambda: mail.send({"email": "me@example.com"}, mail.EmailMessage())):
        with pytest.raises(ssl.SSLCertVerificationError):
            attempt()
    assert impostor == []


def test_the_impostor_would_be_believed_without_the_check(impostor):
    """Shows the test above can fail: this is what Python does by default."""
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=5)
    with pytest.raises(imaplib.IMAP4.error):
        box.login("me@example.com", "s3cret")
    assert b"s3cret" in b"".join(impostor)
