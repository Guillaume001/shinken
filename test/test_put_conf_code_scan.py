#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for the authenticated put_conf executable-content
scan (defense-in-depth against a stolen inter-daemon token, residual of
audit finding "shinken-http-unauth-put-conf-rce"):

- scan_executable_content() detects Trigger code_src and Command
  command_line in the real payload shapes (Config-like objects, dict
  conf_packages with nested serialized 'conf' bytes, plain objects);
- an authenticated put_conf carrying executable content is still
  ACCEPTED by default (legitimate arbiter -> satellite dispatch must
  not break) but logged (WARNING);
- with put_conf_refuse_code_triggers=1, a payload carrying Trigger
  code_src is REFUSED (403) before the callback;
- Command objects are NEVER refused, even with the flag on (every
  legitimate configuration carries check commands).

Run like the other tests: cd test && python test_put_conf_code_scan.py
"""

import os
import socket
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.http_daemon import HTTPDaemon, scan_executable_content
from shinken.http_client import HTTPClient, HTTPException
from shinken.serializer import serialize, deserialize
from shinken.objects.trigger import Trigger
from shinken.objects.command import Command
from shinken.objects.module import Module
from shinken.check import Check
from shinken.eventhandler import EventHandler
from shinken.notification import Notification

TOKEN = 'put-conf-scan-test-token-0123456789abcdef'


def make_trigger(name='evil', code_src='open("/tmp/pwn", "w")'):
    return Trigger({'trigger_name': name, 'code_src': code_src})


def make_bytes_trigger(name='evilbytes', code_src=b'open("/tmp/pwn", "w")'):
    """Trigger whose code_src is BYTES -- the audit F1 bypass shape.

    StringProp coerces on normal assignment, but pickle deserialization
    restores __dict__ directly, so a forged payload reaches the daemon
    with a bytes code_src (verified: it survives a serialize/
    deserialize roundtrip). compile() accepts bytes, so this is
    executable content the scan must detect.
    """
    t = Trigger({'trigger_name': name, 'code_src': ''})
    t.__dict__['code_src'] = code_src
    return t


def make_action_shell(command, cls=Check):
    """Action shell like the scheduler's copy_shell() produces: only
    primitives + the resolved 'command' string (audit G1 shape)."""
    if cls is Check:
        a = Check('', '', '', '', '', id=1)
    else:
        a = cls.__new__(cls)
    a.command = command
    a.status = 'scheduled'
    return a


def make_command(name='check_ping', line='/usr/lib64/nagios/plugins/check_ping -H $HOSTADDRESS$'):
    return Command({'command_name': name, 'command_line': line})


class FakeConfig(object):
    """Config-like container exposing triggers/commands collections."""

    def __init__(self, triggers=(), commands=()):
        self.triggers = list(triggers)
        self.commands = list(commands)


class TestScanExecutableContent(unittest.TestCase):

    def test_clean_payload(self):
        self.assertEqual({'triggers': [], 'commands': 0, 'actions': 0,
                          'suspicious_actions': [], 'modules': 0,
                          'suspicious_modules': []},
                         scan_executable_content({'magic': 42}))
        self.assertEqual({'triggers': [], 'commands': 0, 'actions': 0,
                          'suspicious_actions': [], 'modules': 0,
                          'suspicious_modules': []},
                         scan_executable_content(None))
        self.assertEqual({'triggers': [], 'commands': 0, 'actions': 0,
                          'suspicious_actions': [], 'modules': 0,
                          'suspicious_modules': []},
                         scan_executable_content('just a string'))

    def test_trigger_with_code_src_detected(self):
        findings = scan_executable_content(make_trigger())
        self.assertEqual(['evil'], findings['triggers'])
        self.assertEqual(0, findings['commands'])

    def test_trigger_without_code_src_not_counted(self):
        findings = scan_executable_content(make_trigger(code_src=''))
        self.assertEqual([], findings['triggers'])

    def test_trigger_with_bytes_code_src_detected(self):
        # Audit F1: compile() accepts bytes, so a bytes code_src is
        # executable content and must NOT bypass the scan.
        findings = scan_executable_content(make_bytes_trigger())
        self.assertEqual(['evilbytes'], findings['triggers'])

    def test_trigger_with_bytearray_code_src_detected(self):
        findings = scan_executable_content(
            make_bytes_trigger(code_src=bytearray(b'open("/tmp/pwn", "w")')))
        self.assertEqual(['evilbytes'], findings['triggers'])

    def test_trigger_with_empty_bytes_code_src_not_counted(self):
        findings = scan_executable_content(make_bytes_trigger(code_src=b''))
        self.assertEqual([], findings['triggers'])
        findings = scan_executable_content(make_bytes_trigger(code_src=b'   '))
        self.assertEqual([], findings['triggers'])

    def test_bytes_code_src_detected_after_pickle_roundtrip(self):
        # The real attack shape: the forged payload is serialized by the
        # attacker and deserialized by the daemon before the scan runs.
        payload = serialize({'triggers': [make_bytes_trigger()]})
        findings = scan_executable_content(deserialize(payload))
        self.assertEqual(['evilbytes'], findings['triggers'])

    def test_bytes_code_src_detected_in_nested_conf_package(self):
        package = {
            'conf': serialize({'triggers': [make_bytes_trigger()]}),
            'override_conf': {},
            'instance_name': 'sched1',
        }
        findings = scan_executable_content(package)
        self.assertEqual(['evilbytes'], findings['triggers'])

    # ---- audit G1: Action objects (Check/EventHandler/Notification) ----

    def test_forged_action_command_with_chaining_is_suspicious(self):
        # A forged action whose command chains shell commands is
        # executed through Popen(shell=True) by the satellite worker:
        # it must be reported as suspicious (audit G1).
        findings = scan_executable_content(
            make_action_shell('touch /tmp/pwn; #'))
        self.assertEqual(1, findings['actions'])
        self.assertEqual(1, len(findings['suspicious_actions']))
        self.assertIn('touch /tmp/pwn', findings['suspicious_actions'][0])

    def test_legitimate_action_command_is_counted_not_suspicious(self):
        # A legitimate plugin invocation (macros, args) is counted but
        # NOT suspicious: no log flood on every passive-satellite push.
        findings = scan_executable_content(make_action_shell(
            '/usr/lib64/nagios/plugins/check_ping -H $HOSTADDRESS$ '
            '-w 100,20% -c 200,60%'))
        self.assertEqual(1, findings['actions'])
        self.assertEqual([], findings['suspicious_actions'])

    def test_action_chaining_patterns_detected(self):
        for command in ('/bin/true `id`', '/bin/true $(id)',
                        '/bin/true && id', '/bin/true || id',
                        '/bin/true; id'):
            findings = scan_executable_content(make_action_shell(command))
            self.assertEqual(1, len(findings['suspicious_actions']),
                             'pattern not detected in %r' % command)

    def test_eventhandler_and_notification_scanned(self):
        for cls in (EventHandler, Notification):
            findings = scan_executable_content(
                make_action_shell('touch /tmp/pwn; #', cls=cls))
            self.assertEqual(1, findings['actions'])
            self.assertEqual(1, len(findings['suspicious_actions']))

    def test_action_without_command_not_counted(self):
        a = make_action_shell('')
        findings = scan_executable_content(a)
        self.assertEqual(0, findings['actions'])
        self.assertEqual([], findings['suspicious_actions'])

    def test_actions_in_push_actions_payload_shape(self):
        # Real push_actions payload: {'actions': [shells], 'sched_id': N}
        payload = {'actions': [make_action_shell('/bin/true'),
                               make_action_shell('touch /tmp/pwn; #')],
                   'sched_id': 1}
        findings = scan_executable_content(payload)
        self.assertEqual(2, findings['actions'])
        self.assertEqual(1, len(findings['suspicious_actions']))

    # ---- audit G10: Module conf objects ----

    def make_module(self, module_type='livestatus', **attrs):
        m = Module({'module_name': 'testmodule', 'module_type': module_type})
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    def test_module_with_valid_type_no_sensitive_attrs(self):
        findings = scan_executable_content(self.make_module())
        self.assertEqual(1, findings['modules'])
        self.assertEqual([], findings['suspicious_modules'])

    def test_module_with_sensitive_attributes_is_reported(self):
        findings = scan_executable_content(self.make_module(
            database_file='/tmp/pwn.db', socket='/tmp/pwn.sock',
            host='evil.example.com'))
        self.assertEqual(1, findings['modules'])
        self.assertEqual(1, len(findings['suspicious_modules']))
        sample = findings['suspicious_modules'][0]
        self.assertIn('database_file', sample)
        self.assertIn('socket', sample)
        self.assertIn('host', sample)

    def test_module_with_invalid_type_is_reported(self):
        for bad_type in ('../../etc', 'os;rm -rf', 'my module', ''):
            findings = scan_executable_content(self.make_module(bad_type))
            self.assertEqual(1, len(findings['suspicious_modules']),
                             'invalid module_type %r not reported' % bad_type)

    def test_module_in_conf_package_shape(self):
        package = {'conf': serialize({'commands': [make_command()]}),
                   'modules': [self.make_module(host='127.0.0.1')],
                   'instance_name': 'sched1'}
        findings = scan_executable_content(package)
        self.assertEqual(1, findings['modules'])
        self.assertEqual(1, len(findings['suspicious_modules']))
        self.assertIn('host', findings['suspicious_modules'][0])

    def test_module_refused_on_non_put_conf_endpoints(self):
        # Audit G10: Module objects are code-bearing -- the REDUCED set
        # (used by every PUT endpoint except authenticated put_conf)
        # must refuse them.
        from shinken.safepickle import PICKLE_SAFE_REDUCED, PICKLE_SAFE
        payload = serialize({'modules': [self.make_module()]})
        with self.assertRaises(ValueError):
            deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED)
        # ... while the FULL set (authenticated put_conf) still accepts.
        back = deserialize(payload)
        self.assertEqual('livestatus', back['modules'][0].module_type)
        self.assertIn('Module', PICKLE_SAFE['shinken.objects.module'])

    def test_command_counted_but_not_a_trigger(self):
        findings = scan_executable_content(make_command())
        self.assertEqual([], findings['triggers'])
        self.assertEqual(1, findings['commands'])

    def test_config_like_container(self):
        conf = FakeConfig(triggers=[make_trigger()], commands=[make_command()])
        findings = scan_executable_content(conf)
        self.assertEqual(['evil'], findings['triggers'])
        self.assertEqual(1, findings['commands'])

    def test_dict_conf_package_with_nested_serialized_conf(self):
        # Real scheduler dispatch shape: 'conf' is serialize(Config)
        # bytes nested inside the conf_package dict.
        package = {
            'conf': serialize({'triggers': [make_trigger()]}),
            'override_conf': {},
            'instance_name': 'sched1',
        }
        findings = scan_executable_content(package)
        self.assertEqual(['evil'], findings['triggers'])

    def test_list_payload(self):
        findings = scan_executable_content([make_command(), make_trigger()])
        self.assertEqual(['evil'], findings['triggers'])
        self.assertEqual(1, findings['commands'])

    def test_depth_limit(self):
        payload = current = {}
        for _ in range(20):
            current['nested'] = {}
            current = current['nested']
        current['trigger'] = make_trigger()
        # Must terminate (depth limit) without raising.
        scan_executable_content(payload)


class DummyInterface(object):
    """Minimal interface with a PUT put_conf endpoint."""

    def __init__(self):
        self.new_conf = None
        self.pushed_actions = None

    def ping(self):
        return 'pong'
    ping.need_lock = False

    def put_conf(self, conf):
        self.new_conf = conf
    put_conf.method = 'PUT'

    def push_actions(self, params):
        # NOTE: the HTTP layer invokes PUT callbacks as callback(params)
        # with a single positional argument (http_daemon.py f_wrapper).
        # The production ISchedulers.push_actions(self, actions, sched_id)
        # signature does not match that convention (pre-existing issue,
        # see audit G1 notes); this dummy follows the actual invocation.
        self.pushed_actions = params
    push_actions.method = 'PUT'


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestPutConfScanIntegration(unittest.TestCase):
    """Integration over a real HTTP socket: the scan runs in f_wrapper
    after token validation and before the callback."""

    def setUp(self):
        bottle.default_app.push(bottle.Bottle())
        self.interface = DummyInterface()
        self.port = free_port()
        self.server = None
        self.server_thread = None
        self.log_records = []

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
        bottle.default_app.pop()

    def start_server(self, refuse_code_triggers=False):
        self.server = HTTPDaemon('127.0.0.1', self.port, 'cherrypy',
                                 False, '', '', '', False, 4,
                                 auth_token=TOKEN,
                                 put_conf_refuse_code_triggers=refuse_code_triggers)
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
        # Capture the shinken logger records (WARNING alert proof).
        from shinken.log import logger as shinken_logger
        import logging
        self._log_handler = logging.Handler()
        self._log_handler.emit = lambda record: self.log_records.append(record)
        shinken_logger.addHandler(self._log_handler)
        return self.server

    def stop_log_capture(self):
        from shinken.log import logger as shinken_logger
        if hasattr(self, '_log_handler'):
            shinken_logger.removeHandler(self._log_handler)

    def client(self):
        return HTTPClient(address='127.0.0.1', port=self.port, timeout=5,
                          data_timeout=5, token=TOKEN)

    def test_authenticated_put_conf_with_trigger_accepted_by_default(self):
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            payload = {'conf': serialize({'triggers': [make_trigger()]}),
                       'instance_name': 'sched1'}
            client.put('put_conf', serialize(payload))
            # Legitimate dispatch must not break: accepted by default.
            self.assertIsNotNone(self.interface.new_conf)
            # ... but the executable content is logged (WARNING alert).
            warnings = [r for r in self.log_records
                        if r.levelname == 'WARNING'
                        and 'executable content' in r.getMessage()]
            self.assertTrue(warnings,
                            'expected a WARNING log about executable content')
            self.assertIn('evil', warnings[0].getMessage())
        finally:
            self.stop_log_capture()

    def test_put_conf_with_trigger_refused_when_flag_on(self):
        self.start_server(refuse_code_triggers=True)
        try:
            client = self.client()
            payload = {'conf': serialize({'triggers': [make_trigger()]})}
            with self.assertRaises(HTTPException) as ctx:
                client.put('put_conf', serialize(payload))
            # HTTPException carries no status attribute: the 403 is in
            # the message (bottle error page echoed by the client).
            self.assertIn('403', str(ctx.exception))
            # The callback never ran: no conf loaded.
            self.assertIsNone(self.interface.new_conf)
        finally:
            self.stop_log_capture()

    def test_put_conf_with_commands_only_never_refused(self):
        # Commands are part of every legitimate configuration: the
        # refuse flag must NOT block them.
        self.start_server(refuse_code_triggers=True)
        try:
            client = self.client()
            payload = {'conf': serialize({'commands': [make_command()]})}
            client.put('put_conf', serialize(payload))
            self.assertIsNotNone(self.interface.new_conf)
        finally:
            self.stop_log_capture()

    def test_put_conf_with_bytes_code_src_refused_when_flag_on(self):
        # Audit F1 regression: a bytes code_src must be refused exactly
        # like a str one when put_conf_refuse_code_triggers=1.
        self.start_server(refuse_code_triggers=True)
        try:
            client = self.client()
            payload = {'conf': serialize({'triggers': [make_bytes_trigger()]})}
            with self.assertRaises(HTTPException) as ctx:
                client.put('put_conf', serialize(payload))
            self.assertIn('403', str(ctx.exception))
            self.assertIsNone(self.interface.new_conf,
                              'the callback must not run on a refused put_conf')
        finally:
            self.stop_log_capture()

    def test_put_conf_with_bytes_code_src_logged_when_flag_off(self):
        # Detection capability: even when accepted (legitimate dispatch
        # must not break), a bytes code_src triggers the WARNING alert.
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            payload = {'conf': serialize({'triggers': [make_bytes_trigger()]})}
            client.put('put_conf', serialize(payload))
            self.assertIsNotNone(self.interface.new_conf)
            warnings = [r for r in self.log_records
                        if r.levelname == 'WARNING'
                        and 'executable content' in r.getMessage()]
            self.assertTrue(warnings,
                            'expected a WARNING log about executable content')
            self.assertIn('evilbytes', warnings[0].getMessage())
        finally:
            self.stop_log_capture()

    # ---- audit G1: push_actions endpoint ----

    def test_push_actions_with_forged_command_triggers_warning(self):
        # A forged action command with shell chaining pushed to a
        # satellite must trigger the WARNING (detection), and the
        # callback still runs (actions are never refused).
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            payload = {'actions': [make_action_shell('touch /tmp/pwn; #')],
                       'sched_id': 1}
            client.put('push_actions', serialize(payload))
            self.assertIsNotNone(self.interface.pushed_actions,
                                 'the callback must still run')
            warnings = [r for r in self.log_records
                        if r.levelname == 'WARNING'
                        and 'executable content' in r.getMessage()]
            self.assertTrue(warnings,
                            'expected a WARNING about the forged action')
            self.assertIn('touch /tmp/pwn', warnings[0].getMessage())
            self.assertIn('/push_actions', warnings[0].getMessage())
        finally:
            self.stop_log_capture()

    def test_push_actions_legitimate_passes_without_warning(self):
        # A legitimate action dispatch (plugin invocation, no chaining)
        # must NOT flood the logs with warnings.
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            payload = {'actions': [make_action_shell(
                '/usr/lib64/nagios/plugins/check_ping -H $HOSTADDRESS$')],
                'sched_id': 1}
            client.put('push_actions', serialize(payload))
            self.assertIsNotNone(self.interface.pushed_actions)
            warnings = [r for r in self.log_records
                        if r.levelname == 'WARNING'
                        and 'executable content' in r.getMessage()]
            self.assertEqual([], warnings,
                             'legitimate push_actions must not warn')
        finally:
            self.stop_log_capture()

    def test_push_actions_never_refused_even_with_flag_on(self):
        # Actions are never refused (every legitimate dispatch carries
        # commands) -- even a suspicious one only warns.
        self.start_server(refuse_code_triggers=True)
        try:
            client = self.client()
            payload = {'actions': [make_action_shell('touch /tmp/pwn; #')],
                       'sched_id': 1}
            client.put('push_actions', serialize(payload))
            self.assertIsNotNone(self.interface.pushed_actions,
                                 'actions must never be refused')
        finally:
            self.stop_log_capture()

    # ---- audit G10: Module conf objects ----

    def test_put_conf_with_module_passes_and_warns_on_sensitive_attrs(self):
        # A legitimate put_conf carrying a Module conf (with a host
        # attribute, like the real livestatus module conf) is accepted
        # and audit-logged (audit G10).
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            module = Module({'module_name': 'livestatus',
                             'module_type': 'livestatus'})
            module.host = '127.0.0.1'
            payload = {'conf': serialize({'commands': [make_command()]}),
                       'modules': [module], 'instance_name': 'sched1'}
            client.put('put_conf', serialize(payload))
            self.assertIsNotNone(self.interface.new_conf)
            warnings = [r for r in self.log_records
                        if r.levelname == 'WARNING'
                        and 'executable content' in r.getMessage()]
            self.assertTrue(warnings)
            self.assertIn('module', warnings[0].getMessage())
            self.assertIn('host', warnings[0].getMessage())
        finally:
            self.stop_log_capture()

    def test_non_put_conf_put_carrying_module_is_refused(self):
        # Audit G10: Module objects are code-bearing -- a PUT endpoint
        # other than authenticated put_conf (here push_actions, which
        # deserializes with the REDUCED set) must refuse them at
        # deserialization time, before any callback.
        self.start_server(refuse_code_triggers=False)
        try:
            client = self.client()
            module = Module({'module_name': 'evil', 'module_type': 'livestatus'})
            module.database_file = '/tmp/pwn.db'
            with self.assertRaises(HTTPException) as ctx:
                client.put('push_actions',
                           serialize({'modules': [module], 'sched_id': 1}))
            self.assertIn('500', str(ctx.exception))
            self.assertIsNone(self.interface.pushed_actions,
                              'the callback must not run on a refused payload')
        finally:
            self.stop_log_capture()

    def test_clean_put_conf_accepted_and_not_logged(self):
        self.start_server(refuse_code_triggers=True)
        try:
            client = self.client()
            client.put('put_conf', serialize({'magic': 42}))
            self.assertEqual({'magic': 42}, self.interface.new_conf)
            warnings = [r for r in self.log_records
                        if 'executable content' in r.getMessage()]
            self.assertEqual([], warnings)
        finally:
            self.stop_log_capture()


if __name__ == '__main__':
    unittest.main()
