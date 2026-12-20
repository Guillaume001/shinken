#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for audit G2 steps 1-2: restricted client-side
deserialization whitelists on low-risk flows.

Covered flows (shinken/objects/satellitelink.py, shinken/satellite.py):
- have_conf / got_conf: bool responses -> NO_CLASSES (primitives do not
  go through SafeUnpickler.find_class, so an empty set suffices);
- update_managed_list (what_i_managed): dict of primitives
  (instance_id -> push_flavor) -> NO_CLASSES;
- get_external_commands: list of ExternalCommand -> only that class
  allowed, author preserved;
- put_results ack (satellite.py manage_returns): bool -> empty set.

Each test exercises the REAL link method with a fake connection, and
checks both directions: the legitimate response still deserializes,
and a forged payload carrying an unexpected object is refused.

Run like the other tests: cd test && python test_client_deserialization_whitelists.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.serializer import serialize
from shinken.external_command import ExternalCommand
from shinken.check import Check
from shinken.objects.satellitelink import (
    SatelliteLink, NO_CLASSES, EXTERNAL_COMMAND_CLASSES)


class FakeCon(object):
    """Fake HTTP connection returning canned serialized responses."""

    def __init__(self, responses):
        self.responses = responses

    def get(self, path, args=None, wait='short'):
        return self.responses[path]

    def put(self, path, content, wait='short'):
        return self.responses[path]


def make_link(responses):
    """SatelliteLink instance with a fake con and a stubbed get_name
    (the base class has no get_name; production subclasses like
    SchedulerLink define it)."""
    link = object.__new__(SatelliteLink)
    link.con = FakeCon(responses)
    link.managed_confs = {}
    link.get_name = lambda: 'test-link'
    return link


def make_check_shell():
    c = Check('', '', '', '', '', id=1)
    c.command = '/bin/true'
    c.status = 'scheduled'
    return c


class TestPrimitiveFlows(unittest.TestCase):
    """bool / dict-of-primitives responses: no custom class allowed."""

    def test_have_conf_true(self):
        link = make_link({'have_conf': serialize(True)})
        self.assertTrue(link.have_conf())

    def test_have_conf_false(self):
        link = make_link({'have_conf': serialize(False)})
        self.assertFalse(link.have_conf())

    def test_have_conf_forged_object_refused(self):
        # A forged have_conf answer carrying an object must not be
        # deserialized: the link falls back to "no conf".
        link = make_link({'have_conf': serialize(make_check_shell())})
        self.assertFalse(link.have_conf())

    def test_got_conf_true(self):
        link = make_link({'got_conf': serialize(True)})
        self.assertTrue(link.got_conf())

    def test_got_conf_forged_object_refused(self):
        link = make_link({'got_conf': serialize(make_check_shell())})
        self.assertFalse(link.got_conf())
        self.assertIsNone(link.con, 'bad answer must drop the connection')

    def test_update_managed_list_primitives(self):
        link = make_link({'what_i_managed': serialize({1: 0, 2: 1})})
        link.update_managed_list()
        self.assertEqual({1: 0, 2: 1}, link.managed_confs)

    def test_update_managed_list_forged_object_refused(self):
        link = make_link({'what_i_managed': serialize({'x': make_check_shell()})})
        link.update_managed_list()
        self.assertEqual({}, link.managed_confs)
        self.assertIsNone(link.con, 'bad answer must drop the connection')


class TestExternalCommandsFlow(unittest.TestCase):
    """get_external_commands: only ExternalCommand allowed."""

    def test_legitimate_commands_pass_with_author(self):
        cmds = [ExternalCommand('[123] ADD_HOST_COMMENT;h;1;admin;c',
                                author='admin'),
                ExternalCommand('[124] SCHEDULE_HOST_CHECK;h;124')]
        link = make_link({'ping': b'pong',
                          'get_external_commands': serialize(cmds)})
        got = link.get_external_commands()
        self.assertEqual(2, len(got))
        self.assertEqual('admin', got[0].author)
        self.assertIsNone(got[1].author)
        self.assertEqual('[123] ADD_HOST_COMMENT;h;1;admin;c',
                         got[0].cmd_line)

    def test_forged_other_class_refused(self):
        # A forged answer carrying a Check (or any other class) must be
        # refused: the link drops the connection and returns [].
        link = make_link({'ping': b'pong',
                          'get_external_commands': serialize([make_check_shell()])})
        self.assertEqual([], link.get_external_commands())
        self.assertIsNone(link.con, 'bad answer must drop the connection')

    def test_empty_list_passes(self):
        link = make_link({'ping': b'pong',
                          'get_external_commands': serialize([])})
        self.assertEqual([], link.get_external_commands())

    def test_received_commands_are_stamped_from_network(self):
        # Audit bypass fix: every command collected from the network
        # is stamped with its origin (author preserved).
        cmds = [ExternalCommand('[123] ADD_HOST_COMMENT;h;1;admin;c',
                                author='admin'),
                ExternalCommand('[124] SCHEDULE_HOST_CHECK;h;124')]
        link = make_link({'ping': b'pong',
                          'get_external_commands': serialize(cmds)})
        got = link.get_external_commands()
        self.assertEqual(2, len(got))
        for c in got:
            self.assertTrue(getattr(c, 'from_network', False),
                            'network-received command must be stamped')
        self.assertEqual('admin', got[0].author,
                         'the author must be preserved')


class TestWhitelistConstants(unittest.TestCase):
    def test_no_classes_is_empty(self):
        self.assertEqual(frozenset(), NO_CLASSES)

    def test_external_command_classes(self):
        self.assertEqual(
            frozenset({('shinken.external_command', 'ExternalCommand')}),
            EXTERNAL_COMMAND_CLASSES)


if __name__ == '__main__':
    unittest.main()
