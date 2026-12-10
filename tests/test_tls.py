import socket
import ssl
from contextlib import contextmanager
from functools import partial
from http.client import RemoteDisconnected
from select import select
from socketserver import BaseRequestHandler, TCPServer
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import State

from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import encode_paper
from ghostpaper.hub.app import app
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.sealing import tls
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.terminal.client import hub_sender, post
from ghostpaper.terminal.exam import DIRECTORY, create_app


@contextmanager
def recording_proxy(address):
    host, port = address.split(":")
    requests, responses = bytearray(), bytearray()

    class Forward(BaseRequestHandler):
        def handle(self):
            with socket.create_connection((host, int(port)), timeout=10) as hub:
                terminal = self.request
                routes = {terminal: (hub, requests), hub: (terminal, responses)}
                while readable := select(routes, [], [], 10)[0]:
                    for source in readable:
                        chunk = source.recv(65536)
                        if not chunk:
                            return
                        destination, capture = routes[source]
                        capture.extend(chunk)
                        destination.sendall(chunk)

    with TCPServer(("127.0.0.1", 0), Forward) as proxy:
        thread = Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"127.0.0.1:{proxy.server_address[1]}", requests, responses
        finally:
            proxy.shutdown()
            thread.join()


@pytest.mark.parametrize("encrypted", [False, True], ids=["plain-http", "tls"])
def test_hub_link(tmp_path, monkeypatch, encrypted):
    candidate = "C042-001"
    bank = make_bank(0)
    question = bank.by_topic(0)[0]
    terminal_key, board_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    terminals = {candidate: terminal_key.public_key()}
    session = ExamSession(
        tmp_path / "answers.sqlite",
        exam="VTX14",
        slot=1,
        centre=42,
        paper=encode_paper(bank, "P0042", 1, [question.qid]),
        terminals=terminals,
        hub_key=Ed25519PrivateKey.generate(),
    )
    manifest = approve_terminal(DIRECTORY, board_key)
    gate = TerminalGate(board_key.public_key(), manifest, terminals)
    monkeypatch.setattr(app, "state", State({"terminal_gate": gate, "exam": session}))

    versions = []
    wrap_socket = ssl.SSLContext.wrap_socket

    def record_version(context, *args, **kwargs):
        context.verify_flags |= ssl.VERIFY_X509_STRICT
        connection = wrap_socket(context, *args, **kwargs)
        versions.append(connection.version())
        return connection

    certificates = None
    send = post
    if encrypted:
        certificates = tmp_path / "tls"
        tls.write_certificates(certificates)
        send = hub_sender(certificates / "board-ca.pem")
        monkeypatch.setattr(ssl.SSLContext, "wrap_socket", record_version)

    with serve(app, certificates=certificates) as hub, recording_proxy(hub) as (address, requests, responses):
        with TestClient(create_app(candidate, terminal_key, address, send=send)) as terminal:
            page = terminal.get("/")
            assert page.status_code == 200
            assert question.text in page.text
            result = terminal.post("/submit", json={"answers": {question.qid: "B"}})
            assert result.status_code == 200
            assert result.json()["status"] == "submitted"

    session.close()
    sheet = session.export_upload()["sheets"][0]["sheet"].encode()
    if encrypted:
        assert versions == ["TLSv1.3"] * 3
        assert requests and responses
        for secret in (question.text.encode(), candidate.encode(), sheet):
            assert secret not in requests
            assert secret not in responses
    else:
        assert question.text.encode() in responses
        assert candidate.encode() in requests
        assert sheet in requests


def test_other_ca_is_refused(tmp_path):
    board, other = tmp_path / "board", tmp_path / "other"
    tls.write_certificates(board)
    tls.write_certificates(other)
    send = hub_sender(board / "board-ca.pem")
    with serve(FastAPI(), certificates=other) as hub, pytest.raises(ssl.SSLCertVerificationError):
        send(hub, "/terminal/challenge", {})


def test_other_name_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        tls, "issue_hub_certificate", partial(tls.issue_hub_certificate, name="other.ghostpaper")
    )
    tls.write_certificates(tmp_path)
    send = hub_sender(tmp_path / "board-ca.pem")
    with serve(FastAPI(), certificates=tmp_path) as hub:
        with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
            send(hub, "/terminal/challenge", {})


def test_plain_http_hub_is_refused(tmp_path):
    tls.write_certificates(tmp_path)
    send = hub_sender(tmp_path / "board-ca.pem")
    with serve(FastAPI()) as hub, pytest.raises(OSError):
        send(hub, "/terminal/challenge", {})


def test_plain_http_client_is_refused(tmp_path):
    tls.write_certificates(tmp_path)
    with (
        serve(FastAPI(), certificates=tmp_path) as hub,
        pytest.raises((RemoteDisconnected, ConnectionResetError)),
    ):
        post(hub, "/terminal/challenge", {})
