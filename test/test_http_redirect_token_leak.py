#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for audit finding F2: X-Shinken-Token leak through
HTTP redirects.

The inter-daemon token is set as a requests SESSION header, so every
request of an HTTPClient carries it. requests only strips the
Authorization and Cookie headers on cross-origin redirects -- custom
headers like X-Shinken-Token are forwarded as-is. With
allow_redirects=True (the previous behavior), a malicious or
compromised endpoint answering 302 with a Location to an attacker-
controlled host received the inter-daemon token.

These tests run two real HTTP servers on loopback:
- "daemon" (A): answers 302 with Location pointing to "attacker" (B);
- "attacker" (B): records every request it receives (path + headers).

Expected after the fix: the client does NOT follow the redirect (the
302 raises HTTPException via _check_response) and the attacker server
receives NOTHING -- in particular no X-Shinken-Token header.

A control test proves the setup actually detects the leak: forcing
allow_redirects=True on the same session makes the attacker receive
the request WITH the token header (the pre-fix behavior).

Run like the other tests: cd test && python test_http_redirect_token_leak.py
"""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.http_client import HTTPClient, HTTPException
from shinken.misc import sharedsecret

TOKEN = 'redirect-leak-test-token-0123456789abcdef'


class RecordingHandler(BaseHTTPRequestHandler):
    """Records every request (path + headers) into server.requests."""

    def _record(self):
        self.server.requests.append({
            'method': self.command,
            'path': self.path,
            'headers': {k.lower(): v for k, v in self.headers.items()},
        })

    def do_GET(self):
        self._record()
        self._answer()

    def do_PUT(self):
        self._record()
        length = int(self.headers.get('Content-Length') or 0)
        if length:
            self.rfile.read(length)
        self._answer()

    def _answer(self):
        body = self.server.response_body
        self.send_response(self.server.response_status)
        for name, value in self.server.response_headers:
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # silence


def start_server(status, body=b'ok', headers=()):
    server = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
    server.requests = []
    server.response_status = status
    server.response_body = body
    server.response_headers = list(headers)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class TestRedirectTokenLeak(unittest.TestCase):

    def setUp(self):
        # "attacker" server: records everything, answers 200.
        self.attacker = start_server(200, b'stolen')
        self.attacker_port = self.attacker.server_address[1]
        # "daemon" server: answers 302 redirecting to the attacker.
        self.daemon = start_server(
            302, b'', headers=[('Location',
                                'http://127.0.0.1:%d/steal' % self.attacker_port)])
        self.daemon_port = self.daemon.server_address[1]

    def tearDown(self):
        self.daemon.shutdown()
        self.attacker.shutdown()
        self.daemon.server_close()
        self.attacker.server_close()

    def client(self):
        return HTTPClient(address='127.0.0.1', port=self.daemon_port,
                          timeout=5, data_timeout=5, token=TOKEN)

    def test_get_does_not_follow_redirect_and_leaks_nothing(self):
        client = self.client()
        with self.assertRaises(HTTPException):
            client.get('ping')
        self.assertEqual([], self.attacker.requests,
                         'the redirect target must receive NO request at all')

    def test_put_does_not_follow_redirect_and_leaks_nothing(self):
        client = self.client()
        with self.assertRaises(HTTPException):
            client.put('put_conf', b'payload')
        self.assertEqual([], self.attacker.requests,
                         'the redirect target must receive NO request at all')

    def test_control_forced_redirect_leaks_the_token(self):
        """Control: with allow_redirects=True (the pre-fix behavior) the
        attacker DOES receive the request with the X-Shinken-Token
        header -- proving these tests detect the leak."""
        client = self.client()
        url = 'http://127.0.0.1:%d/ping' % self.daemon_port
        response = client.session.get(url, timeout=5, allow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertEqual(b'stolen', response.content)
        self.assertEqual(1, len(self.attacker.requests))
        leaked = self.attacker.requests[0]['headers']
        self.assertEqual(TOKEN, leaked.get(sharedsecret.HEADER_NAME.lower()),
                         'control: the token must be observable on the '
                         'redirect target with allow_redirects=True')

    def test_normal_200_still_works(self):
        # No regression on the nominal path: a direct 200 answer is
        # returned normally.
        self.daemon.response_status = 200
        self.daemon.response_body = b'pong'
        self.daemon.response_headers = []
        client = self.client()
        self.assertEqual(b'pong', client.get('ping'))
        self.assertEqual([], self.attacker.requests)


if __name__ == '__main__':
    unittest.main()
