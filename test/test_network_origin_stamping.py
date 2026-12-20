#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for server-side network-origin stamping of received
external commands (audit F1d).

Problem: the from_network marker of the fail-closed author=None check
was stamped CLIENT-side (SatelliteLink.get_external_commands). The
scheduler's PUT /run_external_commands endpoint did not stamp it, so a
command with author=None and NO marker (or a forged from_network=False)
sailed through as « internal ». The fix: the network endpoint stamps
the origin itself at reception, OVERWRITING any client-carried value
(never trust the client). Endpoint inventory: schedulerdaemon
IForArbiter.run_external_commands is the ONLY network endpoint
receiving ExternalCommand objects.

Covers:
- unit: stamp_network_origin (stamps, overwrites forged False,
  recurses, ignores strings, depth bound);
- wiring: the real schedulerdaemon callback stamps before delegating;
- integration over a real HTTP socket: PUT /run_external_commands with
  author=None and no marker -> stamped then REFUSED by
  enforce_command_authorization; forged from_network=False -> still
  stamped then refused; authorized author -> accepted; local
  core-generated command (no network transit) keeps its internal pass.

Run like the other tests: cd test && python test_network_origin_stamping.py
"""

import os
import socket
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.external_command import (
    ExternalCommand, ExternalCommandManager, stamp_network_origin)
from shinken.daemons.schedulerdaemon import IForArbiter
from shinken.http_daemon import HTTPDaemon
from shinken.http_client import HTTPClient, HTTPException
from shinken.serializer import serialize

TOKEN = 'network-stamping-test-token-0123456789abcdef'


class FakeContacts(object):
    def __init__(self, mapping):
        self.mapping = mapping

    def find_by_name(self, name):
        return self.mapping.get(name)


def make_manager(enforce=True, contacts=None):
    import tempfile
    conf = SimpleNamespace(
        hosts=None, services=None, hostgroups=None, commands=None,
        servicegroups=None, contactgroups=None, timeperiods=None,
        contacts=contacts or FakeContacts({}),
        command_file=os.path.join(tempfile.mkdtemp(), 'nagios.cmd'),
        log_external_commands=False,
        enforce_command_authorization=enforce,
    )
    manager = ExternalCommandManager(conf, 'applyer')
    manager.get_command_and_args = Mock(
        return_value={'global': False, 'c_name': 'add_host_comment', 'args': []})
    manager.add_host_comment = Mock()
    return manager


class FakeSched(object):
    """Stands in for app.sched: resolves received commands with a real
    ExternalCommandManager (like scheduler.run_external_command does
    for object commands)."""

    def __init__(self, manager):
        self.manager = manager
        self.received = []

    def run_external_commands(self, cmds):
        for cmd in cmds:
            self.received.append(cmd)
            if isinstance(cmd, ExternalCommand):
                self.manager.resolve_command(cmd)
            else:
                self.manager.resolve_command(ExternalCommand(cmd))


class TestStampNetworkOriginUnit(unittest.TestCase):

    def test_stamps_plain_command(self):
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        self.assertFalse(cmd.from_network)
        stamp_network_origin([cmd])
        self.assertTrue(cmd.from_network)

    def test_overwrites_forged_client_value(self):
        # A forged client explicitly sends from_network=False: the
        # receiving endpoint must overwrite it.
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = False
        stamp_network_origin([cmd])
        self.assertTrue(cmd.from_network)

    def test_recurses_dicts_and_nested_lists(self):
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        payload = {'cmds': [[cmd]], 'other': 42}
        stamp_network_origin(payload)
        self.assertTrue(cmd.from_network)

    def test_ignores_strings_and_primitives(self):
        # Raw command strings cannot carry the marker (documented
        # residual: receiver -> scheduler hop).
        stamp_network_origin(['[1] ADD_HOST_COMMENT;h;1;a;c', 42, None])
        # no exception, nothing to stamp

    def test_depth_bound_terminates(self):
        current = {}
        root = current
        for _ in range(20):
            current['nested'] = {}
            current = current['nested']
        current['cmd'] = ExternalCommand('[1] X;y;1;a;c')
        stamp_network_origin(root)  # must terminate


class TestCallbackWiring(unittest.TestCase):

    def test_real_callback_stamps_before_delegating(self):
        manager = make_manager(enforce=True)
        app = SimpleNamespace(sched=FakeSched(manager))
        iface = IForArbiter(app)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        iface.run_external_commands([cmd])
        self.assertTrue(app.sched.received[0].from_network,
                        'the endpoint must stamp at reception')


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestNetworkStampingIntegration(unittest.TestCase):
    """End-to-end over a real HTTP socket with the REAL schedulerdaemon
    callback registered: the server stamps at reception, then the
    fail-closed authorization applies."""

    def setUp(self):
        bottle.default_app.push(bottle.Bottle())
        self.port = free_port()
        self.server = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
        bottle.default_app.pop()

    def start_server(self, manager):
        app = SimpleNamespace(sched=FakeSched(manager))
        self.iface = IForArbiter(app)
        self.app = app
        self.server = HTTPDaemon('127.0.0.1', self.port, 'cherrypy',
                                 False, '', '', '', False, 4,
                                 auth_token=TOKEN)
        self.server.register(self.iface)
        self.server_thread = threading.Thread(target=self.server.run, daemon=True)
        self.server_thread.start()
        for _ in range(50):
            try:
                s = socket.create_connection(('127.0.0.1', self.port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail('server did not start listening on port %d' % self.port)

    def client(self):
        return HTTPClient(address='127.0.0.1', port=self.port, timeout=5,
                          data_timeout=5, token=TOKEN)

    def put_commands(self, cmds):
        self.client().put('run_external_commands', serialize(cmds))

    def test_author_none_without_marker_refused_end_to_end(self):
        # F1d: a network command with author=None and NO marker (the
        # historical bypass shape) must be stamped by the server then
        # refused by enforce_command_authorization.
        manager = make_manager(enforce=True)
        self.start_server(manager)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')  # no marker
        self.assertFalse(cmd.from_network)
        self.put_commands([cmd])
        # The server stamped it at reception...
        self.assertTrue(self.app.sched.received[0].from_network)
        # ...and the authorization refused it (never executed).
        self.assertFalse(manager.add_host_comment.called)

    def test_forged_from_network_false_still_stamped_and_refused(self):
        manager = make_manager(enforce=True)
        self.start_server(manager)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = False  # forged client value
        self.put_commands([cmd])
        self.assertTrue(self.app.sched.received[0].from_network,
                        'client-carried from_network must be overwritten')
        self.assertFalse(manager.add_host_comment.called)

    def test_authorized_author_accepted_end_to_end(self):
        contacts = FakeContacts({
            'john': SimpleNamespace(can_submit_commands=True, is_admin=False),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        self.start_server(manager)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c', author='john')
        self.put_commands([cmd])
        self.assertTrue(self.app.sched.received[0].from_network)
        self.assertTrue(manager.add_host_comment.called)

    def test_unauthorized_author_refused_end_to_end(self):
        contacts = FakeContacts({
            'guest': SimpleNamespace(can_submit_commands=False, is_admin=False),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        self.start_server(manager)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c', author='guest')
        self.put_commands([cmd])
        self.assertFalse(manager.add_host_comment.called)

    def test_local_internal_command_keeps_its_pass(self):
        # Local core-generated commands never transit a network
        # endpoint: no stamping, internal pass preserved.
        manager = make_manager(enforce=True)
        cmd = ExternalCommand('[1] ADD_HOST_COMMENT;h;1;a;c')
        manager.resolve_command(cmd)
        self.assertFalse(cmd.from_network)
        self.assertTrue(manager.add_host_comment.called)


if __name__ == '__main__':
    unittest.main()
