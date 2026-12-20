#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for the push_actions repair and the strong
validation of pushed commands (audit G1 follow-up).

Context: the production callback ISchedulers.push_actions(self, actions,
sched_id) did not match the real HTTP invocation callback(params)
(http_daemon.py f_wrapper calls PUT callbacks with the deserialized body
as a single argument), so the passive-satellite push path raised
TypeError before the callback and was dead. The callback is repaired to
accept the real payload shape {'actions': [...], 'sched_id': N} sent by
scheduler.py push_actions_to_passives_satellites.

A satellite's local configuration carries no Command definitions
(only 'global' + 'schedulers' connection parameters from
give_satellite_cfg), so exact matching of pushed commands against known
commands is impossible. The arbitrated fallback: any pushed action whose
command carries shell chaining / substitution patterns (';', '`', '$(',
'&&', '||') is REFUSED (403, nothing queued, never executed) -- the
worker would run it through Popen with shell=True. The active pull path
(get_checks) keeps the historical behaviour.

Covers:
- unit: has_shell_chaining patterns (str and bytes);
- unit: the repaired callback signature accepts the real payload shape;
- unit: add_actions refuses forged commands atomically and keeps the
  active pull path unchanged;
- integration over a real HTTP socket: legitimate passive push accepted
  end-to-end, forged command refused 403 with nothing queued and a
  WARNING log carrying the client IP, mixed batch refused atomically.

Run like the other tests: cd test && python test_push_actions_validation.py
"""

import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.action import has_shell_chaining
from shinken.http_daemon import HTTPDaemon
from shinken.http_client import HTTPClient, HTTPException
from shinken.satellite import ISchedulers, Satellite, RefusedActionError
from shinken.serializer import serialize
from shinken.check import Check

TOKEN = 'push-actions-test-token-0123456789abcdef'

LEGIT_COMMAND = '/usr/lib64/nagios/plugins/check_ping -H 127.0.0.1 -w 100,20% -c 200,40%'
FORGED_COMMAND = 'touch /tmp/pwn; #'


def make_action_shell(command, action_id=1):
    """Action shell like the scheduler's copy_shell() produces: only
    primitives + the resolved 'command' string."""
    a = Check('', '', '', '', '', id=action_id)
    a.command = command
    a.status = 'scheduled'
    return a


class FakeSatelliteApp(object):
    """Minimal satellite app exercising the REAL Satellite.add_actions
    and assign_to_a_queue queueing contract."""

    # Reuse the production method unmodified.
    add_actions = Satellite.add_actions

    def __init__(self):
        self.schedulers = {1: {'actions': {}}}
        self.queued = []

    def assign_to_a_queue(self, a):
        self.queued.append(a)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestHasShellChaining(unittest.TestCase):

    def test_chaining_patterns_detected(self):
        for command in ('touch /tmp/pwn; #',
                        'id `whoami`',
                        'id $(whoami)',
                        'true && id',
                        'true || id'):
            self.assertTrue(has_shell_chaining(command), command)

    def test_bytes_command_detected(self):
        # pickle restores __dict__ directly: a forged payload can carry
        # a bytes command (audit F1 shape).
        self.assertTrue(has_shell_chaining(b'touch /tmp/pwn; #'))

    def test_legitimate_command_clean(self):
        self.assertFalse(has_shell_chaining(LEGIT_COMMAND))
        self.assertFalse(has_shell_chaining(''))
        self.assertFalse(has_shell_chaining(None))
        self.assertFalse(has_shell_chaining(42))


class TestPushActionsCallbackUnit(unittest.TestCase):

    def test_callback_accepts_real_payload_shape(self):
        # The HTTP layer invokes PUT callbacks as callback(params).
        # The old signature (self, actions, sched_id) raised TypeError
        # here; the repaired one must accept the scheduler payload.
        app = FakeSatelliteApp()
        iface = ISchedulers(app)
        iface.push_actions({'actions': [make_action_shell(LEGIT_COMMAND)],
                            'sched_id': 1})
        self.assertEqual(1, len(app.queued))
        self.assertEqual(LEGIT_COMMAND, app.queued[0].command)
        self.assertEqual(1, app.queued[0].sched_id)
        self.assertEqual('queue', app.queued[0].status)

    def test_add_actions_refuses_forged_command_atomically(self):
        app = FakeSatelliteApp()
        batch = [make_action_shell(LEGIT_COMMAND, action_id=1),
                 make_action_shell(FORGED_COMMAND, action_id=2)]
        with self.assertRaises(RefusedActionError):
            app.add_actions(batch, 1, refuse_shell_chaining=True)
        # Atomic refusal: NOTHING was queued, not even the legit action.
        self.assertEqual([], app.queued)

    def test_add_actions_active_pull_path_unchanged(self):
        # Deliberate scope decision: the active pull path (get_checks in
        # do_get_new_actions) keeps the historical behaviour; the strong
        # refusal applies to the pushed (passive) path only.
        app = FakeSatelliteApp()
        app.add_actions([make_action_shell(FORGED_COMMAND)], 1)
        self.assertEqual(1, len(app.queued))


class TestPushActionsIntegration(unittest.TestCase):
    """End-to-end over a real HTTP socket: token check, reduced-set
    deserialization, G1 scan, repaired callback, command validation."""

    def setUp(self):
        bottle.default_app.push(bottle.Bottle())
        self.app = FakeSatelliteApp()
        self.interface = ISchedulers(self.app)
        self.port = free_port()
        self.server = None
        self.log_records = []

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
        bottle.default_app.pop()
        self.stop_log_capture()

    def start_server(self):
        self.server = HTTPDaemon('127.0.0.1', self.port, 'cherrypy',
                                 False, '', '', '', False, 4,
                                 auth_token=TOKEN)
        self.server.register(self.interface)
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
        from shinken.log import logger as shinken_logger
        import logging
        self._log_handler = logging.Handler()
        self._log_handler.emit = lambda record: self.log_records.append(record)
        shinken_logger.addHandler(self._log_handler)

    def stop_log_capture(self):
        from shinken.log import logger as shinken_logger
        if hasattr(self, '_log_handler'):
            shinken_logger.removeHandler(self._log_handler)

    def client(self):
        return HTTPClient(address='127.0.0.1', port=self.port, timeout=5,
                          data_timeout=5, token=TOKEN)

    def test_legitimate_passive_push_accepted_end_to_end(self):
        # The legitimate passive flow (scheduler -> passive satellite)
        # must work end to end with the repaired signature.
        self.start_server()
        client = self.client()
        payload = {'actions': [make_action_shell(LEGIT_COMMAND, action_id=1),
                               make_action_shell(LEGIT_COMMAND, action_id=2)],
                   'sched_id': 1}
        client.put('push_actions', serialize(payload))
        self.assertEqual(2, len(self.app.queued))
        for a in self.app.queued:
            self.assertEqual(1, a.sched_id)
            self.assertEqual('queue', a.status)

    def test_forged_command_refused_403_nothing_queued(self):
        self.start_server()
        client = self.client()
        payload = {'actions': [make_action_shell(FORGED_COMMAND)],
                   'sched_id': 1}
        with self.assertRaises(HTTPException) as ctx:
            client.put('push_actions', serialize(payload))
        self.assertIn('403', str(ctx.exception))
        # Never queued, never executed.
        self.assertEqual([], self.app.queued)
        # Explicit WARNING with the client IP at the refusal point.
        warnings = [r for r in self.log_records
                    if r.levelname == 'WARNING'
                    and 'Refused push_actions' in r.getMessage()]
        self.assertTrue(warnings,
                        'expected a WARNING log at the refusal point')
        self.assertIn('127.0.0.1', warnings[0].getMessage())
        self.assertIn('touch /tmp/pwn', warnings[0].getMessage())

    def test_mixed_batch_refused_atomically(self):
        self.start_server()
        client = self.client()
        payload = {'actions': [make_action_shell(LEGIT_COMMAND, action_id=1),
                               make_action_shell(FORGED_COMMAND, action_id=2)],
                   'sched_id': 1}
        with self.assertRaises(HTTPException) as ctx:
            client.put('push_actions', serialize(payload))
        self.assertIn('403', str(ctx.exception))
        self.assertEqual([], self.app.queued,
                         'the whole batch must be refused atomically')

    def test_backticks_and_subshell_refused(self):
        self.start_server()
        client = self.client()
        for command in ('id `whoami`', 'id $(whoami)', 'true && id'):
            payload = {'actions': [make_action_shell(command)],
                       'sched_id': 1}
            with self.assertRaises(HTTPException) as ctx:
                client.put('push_actions', serialize(payload))
            self.assertIn('403', str(ctx.exception), command)
        self.assertEqual([], self.app.queued)


if __name__ == '__main__':
    unittest.main()
