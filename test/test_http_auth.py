#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright (C) 2009-2026:
#    Gabes Jean, naparuba@gmail.com
#    Gerhard Lausser, Gerhard.Lausser@consol.de
#    Gregory Starck, g.starck@gmail.com
#    Hartmut Goebel, h.goebel@goebel-consult.de
#
# This file is part of Shinken.
#
# Shinken is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Shinken is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with Shinken.  If not, see <http://www.gnu.org/licenses/>.

"""Tests for the inter-daemon HTTP authentication (X-Shinken-Token).

Covers:
- unit: token check logic (valid/missing/wrong token, exempt endpoints,
  fail-closed without server token, migration escape hatch, constant-time
  comparison);
- integration over real HTTP sockets: server with token vs clients with,
  without, or with a wrong token; fail-closed server without token;
  escape hatch;
- security non-regression: the finding-1 PoC (unauthenticated PUT
  /put_conf carrying a malicious Trigger) must get a 401, load no
  configuration and create no marker file.
"""

import os
import socket
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.http_daemon import HTTPDaemon
from shinken.http_client import HTTPClient, HTTPException
from shinken.misc import sharedsecret
from shinken.serializer import serialize

TOKEN = 'unit-test-token-0123456789abcdef'
WRONG_TOKEN = 'wrong-token'


def make_http_daemon(auth_token='', allow_unauthenticated=False):
    """HTTPDaemon without binding any socket (unit tests of the check)."""
    d = object.__new__(HTTPDaemon)
    d.auth_token = auth_token
    d.allow_unauthenticated = allow_unauthenticated
    return d


def check_token(daemon, cbname, header_value):
    """Run _check_request_token with a mocked bottle request."""
    with patch('shinken.http_daemon.bottle.request') as req:
        req.get_header.return_value = header_value
        return daemon._check_request_token(cbname)


class TestCheckRequestTokenUnit(unittest.TestCase):
    """Unit tests of the token verification logic (no socket)."""

    def test_valid_token_accepted(self):
        d = make_http_daemon(auth_token=TOKEN)
        self.assertTrue(check_token(d, 'put_conf', TOKEN))

    def test_missing_token_refused_401(self):
        d = make_http_daemon(auth_token=TOKEN)
        with self.assertRaises(bottle.HTTPError) as ctx:
            check_token(d, 'put_conf', None)
        self.assertEqual(401, ctx.exception.status_code)

    def test_wrong_token_refused_401(self):
        d = make_http_daemon(auth_token=TOKEN)
        with self.assertRaises(bottle.HTTPError) as ctx:
            check_token(d, 'put_conf', WRONG_TOKEN)
        self.assertEqual(401, ctx.exception.status_code)

    def test_ping_exempt_even_without_server_token(self):
        d = make_http_daemon(auth_token='')
        self.assertTrue(check_token(d, 'ping', None))

    def test_get_running_id_exempt_even_without_server_token(self):
        d = make_http_daemon(auth_token='')
        self.assertTrue(check_token(d, 'get_running_id', None))

    def test_exempt_endpoint_still_accepted_with_token(self):
        d = make_http_daemon(auth_token=TOKEN)
        self.assertTrue(check_token(d, 'ping', TOKEN))

    def test_fail_closed_without_server_token(self):
        # Decision (a): no token configured on the server -> everything
        # but the exempt endpoints gets a 401.
        d = make_http_daemon(auth_token='')
        for cbname in ('put_conf', 'put_results', 'run_external_commands',
                       'get_checks', 'get_broks', 'have_conf',
                       'what_i_managed', 'wait_new_conf', 'push_actions'):
            with self.assertRaises(bottle.HTTPError) as ctx:
                check_token(d, cbname, None)
            self.assertEqual(401, ctx.exception.status_code, cbname)

    def test_fail_closed_even_if_client_sends_a_token(self):
        # The server has no token to compare against: still 401.
        d = make_http_daemon(auth_token='')
        with self.assertRaises(bottle.HTTPError) as ctx:
            check_token(d, 'put_conf', TOKEN)
        self.assertEqual(401, ctx.exception.status_code)

    def test_escape_hatch_allows_unauthenticated(self):
        # Decision (b): http_allow_unauthenticated=1 lets the request
        # through but returns False (token NOT validated).
        d = make_http_daemon(auth_token=TOKEN, allow_unauthenticated=True)
        with self.assertLogs(level='CRITICAL') as logs:
            result = check_token(d, 'put_conf', None)
        self.assertFalse(result)
        self.assertTrue(any('ESCAPE HATCH' in line or 'escape hatch' in line.lower()
                            for line in logs.output))

    def test_escape_hatch_without_server_token(self):
        d = make_http_daemon(auth_token='', allow_unauthenticated=True)
        with self.assertLogs(level='CRITICAL'):
            result = check_token(d, 'put_conf', None)
        self.assertFalse(result)

    def test_escape_hatch_still_validates_good_token(self):
        d = make_http_daemon(auth_token=TOKEN, allow_unauthenticated=True)
        self.assertTrue(check_token(d, 'put_conf', TOKEN))

    def test_compare_digest_is_used(self):
        d = make_http_daemon(auth_token=TOKEN)
        with patch('shinken.http_daemon.hmac.compare_digest',
                   wraps=__import__('hmac').compare_digest) as cd:
            with patch('shinken.http_daemon.bottle.request') as req:
                req.get_header.return_value = TOKEN
                d._check_request_token('put_conf')
        self.assertTrue(cd.called)
        # The compared values are the presented token and the expected one
        args = cd.call_args[0]
        self.assertIn(TOKEN, args)


class DummyInterface(object):
    """Minimal interface exercising the auth layer over real HTTP."""

    def __init__(self):
        self.new_conf = None
        self.data_requests = 0
        self.stuff = None

    def ping(self):
        return 'pong'
    ping.need_lock = False

    def get_running_id(self):
        return '1234.5678'
    get_running_id.need_lock = False

    def put_conf(self, conf):
        self.new_conf = conf
    put_conf.method = 'PUT'

    def get_data(self):
        self.data_requests += 1
        return 'somedata'
    get_data.need_lock = False

    def push_stuff(self, stuff):
        # A PUT endpoint that is NOT put_conf: must always use the
        # reduced PICKLE_SAFE set, even when authenticated.
        self.stuff = stuff
    push_stuff.method = 'PUT'

    def echo_header(self):
        # Returns the X-Shinken-Token header as received by the server:
        # end-to-end proof that the client actually sends it.
        return bottle.request.get_header(sharedsecret.HEADER_NAME) or ''
    echo_header.need_lock = False


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestHTTPAuthIntegration(unittest.TestCase):
    """Integration tests over real HTTP sockets (cherrypy backend)."""

    def setUp(self):
        # Isolated bottle app: routes registered by previous tests must
        # not shadow the ones of this test (bottle.route relays to the
        # current default app).
        bottle.default_app.push(bottle.Bottle())
        self.interface = DummyInterface()
        self.port = free_port()
        self.server = None
        self.server_thread = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
        bottle.default_app.pop()

    def start_server(self, auth_token, allow_unauthenticated=False):
        self.server = HTTPDaemon('127.0.0.1', self.port, 'cherrypy',
                                 False, '', '', '', False, 4,
                                 auth_token=auth_token,
                                 allow_unauthenticated=allow_unauthenticated)
        self.server.register(self.interface)
        self.server_thread = threading.Thread(target=self.server.run, daemon=True)
        self.server_thread.start()
        # Wait for the port to accept connections
        for _ in range(50):
            try:
                s = socket.create_connection(('127.0.0.1', self.port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail('server did not start listening on port %d' % self.port)
        return self.server

    def client(self, token):
        return HTTPClient(address='127.0.0.1', port=self.port, timeout=5,
                          data_timeout=5, token=token)

    def test_nominal_client_with_token_put_conf_ok(self):
        self.start_server(auth_token=TOKEN)
        client = self.client(TOKEN)
        self.assertEqual(b'pong', client.get('ping'))
        client.put('put_conf', serialize({'magic': 42}))
        self.assertEqual({'magic': 42}, self.interface.new_conf)

    def test_client_without_token_gets_401_on_put_conf(self):
        self.start_server(auth_token=TOKEN)
        client = self.client(token='')  # explicitly no header
        self.assertEqual(b'pong', client.get('ping'))  # exempt endpoint
        with self.assertRaises(HTTPException):
            client.put('put_conf', serialize({'magic': 42}))
        self.assertIsNone(self.interface.new_conf)

    def test_client_with_wrong_token_gets_401(self):
        self.start_server(auth_token=TOKEN)
        client = self.client(WRONG_TOKEN)
        with self.assertRaises(HTTPException):
            client.put('put_conf', serialize({'magic': 42}))
        self.assertIsNone(self.interface.new_conf)
        with self.assertRaises(HTTPException):
            client.get('get_data')
        self.assertEqual(0, self.interface.data_requests)

    def test_client_without_token_get_data_401(self):
        # Decision (c): no free GET endpoints besides the exemptions.
        self.start_server(auth_token=TOKEN)
        client = self.client(token='')
        with self.assertRaises(HTTPException):
            client.get('get_data')
        self.assertEqual(0, self.interface.data_requests)

    def test_get_running_id_exempt(self):
        self.start_server(auth_token=TOKEN)
        client = self.client(token='')
        self.assertEqual(b'1234.5678', client.get('get_running_id'))

    def test_token_header_actually_sent_by_requests_client(self):
        """Non-regression (lot 3): the new requests-based client must
        really send the X-Shinken-Token header over the wire."""
        self.start_server(auth_token=TOKEN)
        client = self.client(TOKEN)
        echoed = client.get('echo_header')
        self.assertEqual(TOKEN.encode(), echoed)
        # And a client without token must get a 401 on this endpoint.
        client = self.client(token='')
        with self.assertRaises(HTTPException):
            client.get('echo_header')

    def test_fail_closed_server_without_token(self):
        # Decision (a): server without token -> 401 on everything but the
        # exempt endpoints, even for a client presenting a token.
        self.start_server(auth_token='')
        client = self.client(TOKEN)
        self.assertEqual(b'pong', client.get('ping'))
        with self.assertRaises(HTTPException):
            client.put('put_conf', serialize({'magic': 42}))
        self.assertIsNone(self.interface.new_conf)
        with self.assertRaises(HTTPException):
            client.get('get_data')

    def test_escape_hatch_allows_unauthenticated(self):
        # Decision (b): migration escape hatch.
        self.start_server(auth_token=TOKEN, allow_unauthenticated=True)
        client = self.client(token='')
        client.put('put_conf', serialize({'magic': 42}))
        self.assertEqual({'magic': 42}, self.interface.new_conf)

    def test_security_poc_unauth_put_conf_malicious_trigger(self):
        """Non-regression: replay the finding-1 PoC.

        An unauthenticated PUT /put_conf carrying a malicious Trigger must
        be refused (401), load no configuration and create no marker.
        """
        from shinken.objects.trigger import Trigger

        marker = os.path.join(self._testMethodName + '-pwn-marker')
        marker = os.path.join(os.environ.get('TMPDIR', '/tmp'), marker)
        if os.path.exists(marker):
            os.unlink(marker)

        self.start_server(auth_token=TOKEN)

        # Build a malicious conf package like the finding-1 attack did:
        # a Trigger whose code_src writes a marker file when executed.
        trigger = Trigger({'trigger_name': 'pwn-trigger',
                           'code_src': "open(%r, 'w').write('pwn')" % marker})
        payload = serialize({'conf': {'triggers': [trigger]},
                             'instance_name': 'scheduler-master'})

        # 1. Unauthenticated client: must be refused before any
        #    deserialization or callback execution.
        client = self.client(token='')
        with self.assertRaises(HTTPException):
            client.put('put_conf', payload)
        self.assertIsNone(self.interface.new_conf)
        self.assertFalse(os.path.exists(marker),
                         'unauthenticated put_conf executed the payload!')

        # 2. Wrong token: same refusal.
        client = self.client(WRONG_TOKEN)
        with self.assertRaises(HTTPException):
            client.put('put_conf', payload)
        self.assertIsNone(self.interface.new_conf)
        self.assertFalse(os.path.exists(marker))

        if os.path.exists(marker):
            os.unlink(marker)


class TestHTTPClientTokenHeader(unittest.TestCase):
    """The requests-based client must carry the X-Shinken-Token header."""

    def test_header_present_when_token_given(self):
        saved = sharedsecret.get_default_token()
        try:
            sharedsecret.set_default_token('')
            client = HTTPClient(address='127.0.0.1', port=1, token=TOKEN)
            self.assertEqual(
                TOKEN, client.session.headers.get(sharedsecret.HEADER_NAME))
        finally:
            sharedsecret.set_default_token(saved)

    def test_no_header_when_token_empty(self):
        saved = sharedsecret.get_default_token()
        try:
            sharedsecret.set_default_token('')
            client = HTTPClient(address='127.0.0.1', port=1, token='')
            self.assertIsNone(
                client.session.headers.get(sharedsecret.HEADER_NAME))
        finally:
            sharedsecret.set_default_token(saved)

    def test_default_token_from_process_global(self):
        saved = sharedsecret.get_default_token()
        try:
            sharedsecret.set_default_token('global-token')
            # token=None -> process-wide default
            client = HTTPClient(address='127.0.0.1', port=1)
            self.assertEqual(
                'global-token',
                client.session.headers.get(sharedsecret.HEADER_NAME))
        finally:
            sharedsecret.set_default_token(saved)

    def test_user_agent_mentions_requests(self):
        client = HTTPClient(address='127.0.0.1', port=1, token='')
        self.assertIn('requests:', client.session.headers.get('User-Agent'))

    def test_ssl_verify_on_by_default(self):
        # Security hardening: certificate verification is ON by default
        # (previous pycurl VERIFYPEER=0/VERIFYHOST=0 behavior is gone).
        client = HTTPClient(address='127.0.0.1', port=1, use_ssl=True, token='')
        self.assertTrue(client.session.verify)
        # Explicit opt-out: verify_ssl=False (config tls_verify=0) is the
        # documented migration escape hatch for self-signed certificates.
        opted_out = HTTPClient(address='127.0.0.1', port=1, use_ssl=True,
                               verify_ssl=False, token='')
        self.assertFalse(opted_out.session.verify)

    def test_timeouts_tuple(self):
        client = HTTPClient(address='127.0.0.1', port=1, token='',
                            timeout=3, data_timeout=120)
        self.assertEqual((3, 3), client._timeout('short'))
        self.assertEqual((3, 120), client._timeout('long'))


class TestPickleSafeConditioned(unittest.TestCase):
    """Decision (d): reduced PICKLE_SAFE set by default on endpoints, full
    set only on authenticated put_conf."""

    def setUp(self):
        bottle.default_app.push(bottle.Bottle())
        self.interface = DummyInterface()
        self.port = free_port()
        self.server = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
        bottle.default_app.pop()

    def start_server(self, auth_token=TOKEN):
        self.server = HTTPDaemon('127.0.0.1', self.port, 'cherrypy',
                                 False, '', '', '', False, 4,
                                 auth_token=auth_token)
        self.server.register(self.interface)
        thread = threading.Thread(target=self.server.run, daemon=True)
        thread.start()
        for _ in range(50):
            try:
                s = socket.create_connection(('127.0.0.1', self.port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail('server did not start')

    def _trigger_payload(self):
        from shinken.objects.trigger import Trigger
        trigger = Trigger({'trigger_name': 'pwn-trigger',
                           'code_src': "open('/tmp/should-not-exist', 'w').write('pwn')"})
        return serialize({'triggers': [trigger]})

    def test_authenticated_put_conf_accepts_trigger_full_set(self):
        # Authenticated put_conf: full whitelist (Trigger allowed).
        self.start_server()
        client = HTTPClient(address='127.0.0.1', port=self.port,
                            timeout=5, data_timeout=5, token=TOKEN)
        client.put('put_conf', self._trigger_payload())
        self.assertIsNotNone(self.interface.new_conf)
        trigger = self.interface.new_conf['triggers'][0]
        self.assertEqual('pwn-trigger', trigger.trigger_name)

    def test_authenticated_other_put_endpoint_refuses_trigger(self):
        # Authenticated but NOT put_conf: reduced set -> Trigger refused,
        # the callback must not run.
        self.start_server()
        client = HTTPClient(address='127.0.0.1', port=self.port,
                            timeout=5, data_timeout=5, token=TOKEN)
        with self.assertRaises(HTTPException):
            client.put('push_stuff', self._trigger_payload())
        self.assertIsNone(self.interface.stuff)

    def test_authenticated_other_put_endpoint_accepts_normal_classes(self):
        # The reduced set still allows ordinary classes.
        from shinken.external_command import ExternalCommand
        self.start_server()
        client = HTTPClient(address='127.0.0.1', port=self.port,
                            timeout=5, data_timeout=5, token=TOKEN)
        cmd = ExternalCommand('PROCESS_SERVICE_CHECK_RESULT;h;s;0;ok')
        client.put('push_stuff', serialize([cmd]))
        self.assertIsNotNone(self.interface.stuff)
        self.assertEqual('PROCESS_SERVICE_CHECK_RESULT;h;s;0;ok',
                         self.interface.stuff[0].cmd_line)

    def test_unauthenticated_put_conf_trigger_gets_401_before_deserialize(self):
        # Already covered by the PoC test, asserted here at the pickle
        # level: no deserialization happens at all.
        self.start_server()
        client = HTTPClient(address='127.0.0.1', port=self.port,
                            timeout=5, data_timeout=5, token='')
        with self.assertRaises(HTTPException):
            client.put('put_conf', self._trigger_payload())
        self.assertIsNone(self.interface.new_conf)


class TestDeserializeAllowedClassesUnit(unittest.TestCase):
    """Unit tests of deserialize(allowed_classes=...)."""

    def test_reduced_set_refuses_trigger(self):
        from shinken.objects.trigger import Trigger
        from shinken.safepickle import PICKLE_SAFE_REDUCED
        from shinken.serializer import deserialize
        trigger = Trigger({'trigger_name': 'x', 'code_src': 'pass'})
        payload = serialize([trigger])
        with self.assertRaises(ValueError):
            deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED)

    def test_reduced_set_refuses_command(self):
        from shinken.objects.command import Command
        from shinken.safepickle import PICKLE_SAFE_REDUCED
        from shinken.serializer import deserialize
        cmd = Command({'command_name': 'x', 'command_line': '/bin/true'})
        payload = serialize([cmd])
        with self.assertRaises(ValueError):
            deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED)

    def test_reduced_set_accepts_normal_classes(self):
        from shinken.external_command import ExternalCommand
        from shinken.safepickle import PICKLE_SAFE_REDUCED
        from shinken.serializer import deserialize
        cmd = ExternalCommand('PROCESS_HOST_CHECK_RESULT;h;0;ok')
        payload = serialize([cmd])
        back = deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED)
        self.assertEqual('PROCESS_HOST_CHECK_RESULT;h;0;ok', back[0].cmd_line)

    def test_default_keeps_full_whitelist_backward_compatible(self):
        from shinken.objects.trigger import Trigger
        from shinken.serializer import deserialize
        trigger = Trigger({'trigger_name': 'x', 'code_src': 'pass'})
        payload = serialize([trigger])
        back = deserialize(payload)  # no allowed_classes -> full set
        self.assertEqual('x', back[0].trigger_name)

    def test_reduced_set_excludes_exactly_code_bearing_classes(self):
        from shinken.safepickle import (PICKLE_SAFE, PICKLE_SAFE_REDUCED,
                                        CODE_BEARING_CLASSES)
        full = frozenset((m, n) for m, names in PICKLE_SAFE.items() for n in names)
        self.assertEqual(full - CODE_BEARING_CLASSES, PICKLE_SAFE_REDUCED)
        self.assertIn(('shinken.objects.trigger', 'Trigger'), CODE_BEARING_CLASSES)
        self.assertIn(('shinken.objects.command', 'Command'), CODE_BEARING_CLASSES)


if __name__ == '__main__':
    unittest.main()
