#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tests for the receiver -> scheduler relay: author propagation and
server-side stamping of legacy string relays (audit follow-up).

- the receiver sends ExternalCommand OBJECTS (author + origin markers
  preserved), not raw cmd_line strings;
- the scheduler endpoint normalizes legacy raw strings into
  ExternalCommand objects BEFORE the server-side stamping, so a legacy
  string without author is stamped from_network=True and REFUSED
  (fail-closed when the author is absent -- core and receiver are
  packaged together, matched versions are required);
- a forged from_network=False is overwritten by the server-side
  stamping.

Run like the other tests: cd test && python test_receiver_relay_author.py
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.external_command import (ExternalCommand, ExternalCommandManager,
                                      stamp_network_origin)
from shinken.daemons.schedulerdaemon import IForArbiter
from shinken.daemons.receiverdaemon import Receiver
from shinken.serializer import serialize, deserialize


def make_manager(enforce=True, contacts=None, pipe_path=None, mode='applyer'):
    import tempfile
    conf = SimpleNamespace(
        hosts=None, services=None, hostgroups=None, commands=None,
        servicegroups=None, contactgroups=None, timeperiods=None,
        contacts=contacts or SimpleNamespace(find_by_name=lambda name: None),
        command_file=(pipe_path if pipe_path is not None
                      else os.path.join(tempfile.mkdtemp(), 'nagios.cmd')),
        log_external_commands=False,
        enforce_command_authorization=enforce,
    )
    manager = ExternalCommandManager(conf, mode)
    manager.get_command_and_args = Mock(
        return_value={'global': False, 'c_name': 'add_host_comment', 'args': []})
    manager.add_host_comment = Mock()
    return manager


class FakeContacts(object):
    def __init__(self, mapping):
        self.mapping = mapping

    def find_by_name(self, name):
        return self.mapping.get(name)


class FakeSched(object):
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


class TestSchedulerEndpointNormalization(unittest.TestCase):
    """Chantier F: the scheduler endpoint normalizes legacy strings
    before stamping (fail-closed when the author is absent)."""

    def test_legacy_string_normalized_stamped_refused(self):
        manager = make_manager(enforce=True)
        app = SimpleNamespace(sched=FakeSched(manager))
        iface = IForArbiter(app)
        # A legacy receiver relay: raw cmd_line string, no author.
        iface.run_external_commands(['[123] ADD_HOST_COMMENT;h;1;a;c'])
        received = app.sched.received[0]
        self.assertIsInstance(received, ExternalCommand,
                              'legacy strings must be normalized to objects')
        self.assertTrue(received.from_network,
                        'normalized strings must be stamped network-origin')
        self.assertFalse(manager.add_host_comment.called,
                         'author-less legacy string must be refused')

    def test_object_with_author_accepted(self):
        contacts = FakeContacts({
            'john': SimpleNamespace(can_submit_commands=True, is_admin=False),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        app = SimpleNamespace(sched=FakeSched(manager))
        iface = IForArbiter(app)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john')
        iface.run_external_commands([cmd])
        self.assertTrue(manager.add_host_comment.called)

    def test_object_with_forged_from_network_false_still_stamped(self):
        manager = make_manager(enforce=True)
        app = SimpleNamespace(sched=FakeSched(manager))
        iface = IForArbiter(app)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = False  # forged client value
        iface.run_external_commands([cmd])
        self.assertTrue(app.sched.received[0].from_network)
        self.assertFalse(manager.add_host_comment.called)


class FakeCon(object):
    """Capture what the receiver puts to the scheduler."""

    def __init__(self):
        self.calls = []

    def put(self, path, content, wait='short'):
        self.calls.append((path, content))
        return 'ok'


class TestReceiverRelayPropagatesAuthor(unittest.TestCase):
    """Chantier F: the receiver sends OBJECTS (author preserved)."""

    def make_receiver(self, extcmds):
        receiver = object.__new__(Receiver)
        receiver.direct_routing = True
        receiver.unprocessed_external_commands = []
        receiver.external_commands = []
        receiver.external_command = Mock()
        con = FakeCon()
        receiver.schedulers = {
            1: {'external_commands': list(extcmds), 'con': con},
        }
        receiver.pynag_con_init = Mock()
        return receiver, con

    def test_relay_sends_objects_with_author(self):
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john')
        cmd.from_network = True
        receiver, con = self.make_receiver([cmd])
        receiver.push_external_commands_to_schedulers()
        self.assertEqual(1, len(con.calls))
        path, content = con.calls[0]
        self.assertEqual('run_external_commands', path)
        sent = deserialize(content)
        self.assertEqual(1, len(sent))
        self.assertIsInstance(sent[0], ExternalCommand,
                              'the receiver must relay OBJECTS, not strings')
        self.assertEqual('john', sent[0].author,
                         'the author must be propagated')
        self.assertTrue(sent[0].from_network)

    def test_relay_preserves_fifo_marker(self):
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_local_fifo = True
        receiver, con = self.make_receiver([cmd])
        receiver.push_external_commands_to_schedulers()
        sent = deserialize(con.calls[0][1])
        self.assertTrue(sent[0].from_local_fifo)

    def test_relay_clears_scheduler_queue(self):
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john')
        receiver, con = self.make_receiver([cmd])
        receiver.push_external_commands_to_schedulers()
        self.assertEqual([], receiver.schedulers[1]['external_commands'])


if __name__ == '__main__':
    unittest.main()


if __name__ == '__main__':
    unittest.main()
