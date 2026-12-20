#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tests for the trusted local FIFO command path (audit follow-up).

Chantier E -- local arbiter FIFO = trusted command path:
- commands read from the LOCAL fifo (ExternalCommandManager.get()) are
  marked from_local_fifo=True; the marker survives the arbiter ->
  scheduler relay so the internal pass is preserved end to end;
- a network-received command with author=None and NO fifo marker is
  still REFUSED (F1d fail-closed unchanged);
- stamp_network_origin sets from_network=True and preserves the fifo
  marker;
- the fifo is created with strict permissions (0660).

Run like the other tests: cd test && python test_fifo_trusted_path.py
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.external_command import (ExternalCommand, ExternalCommandManager,
                                      stamp_network_origin)
from shinken.serializer import serialize, deserialize


def make_manager(enforce=True, contacts=None, pipe_path=None, mode='applyer'):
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


class TestFifoTrustedPath(unittest.TestCase):

    def test_fifo_read_marks_from_local_fifo(self):
        tmpdir = tempfile.mkdtemp()
        pipe = os.path.join(tmpdir, 'nagios.cmd')
        os.mkfifo(pipe, 0o660)
        manager = make_manager(pipe_path=pipe)
        # Open a reader first: the O_WRONLY|O_NONBLOCK usability check
        # in open() fails with ENXIO when no reader holds the fifo
        # (pre-existing behavior), so drive get() with an explicit reader.
        manager.fifo = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
        fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, b'[123] ADD_HOST_COMMENT;h;1;a;c\n')
        os.close(fd)
        cmds = manager.get()
        os.close(manager.fifo)
        self.assertEqual(1, len(cmds))
        self.assertTrue(cmds[0].from_local_fifo,
                        'FIFO-read commands must carry the trusted marker')
        self.assertFalse(cmds[0].from_network)
        self.assertIsNone(cmds[0].author)

    def test_fifo_permissions_are_strict(self):
        tmpdir = tempfile.mkdtemp()
        pipe = os.path.join(tmpdir, 'nagios.cmd')
        manager = make_manager(pipe_path=pipe)
        fifo = manager.open()
        try:
            self.assertIsNotNone(fifo,
                                 'open() must succeed on first creation')
            mode = os.stat(pipe).st_mode & 0o777
            self.assertEqual(0o660, mode,
                             'the fifo must be 0660 (owner/group only)')
            import stat
            self.assertTrue(stat.S_ISFIFO(os.stat(pipe).st_mode))
        finally:
            if manager.fifo is not None:
                os.close(manager.fifo)
                manager.fifo = None

    def test_open_without_command_file_returns_none(self):
        # Default config: command_file is empty -> no fifo, no error.
        manager = make_manager(pipe_path='')
        self.assertIsNone(manager.open())

    def test_fifo_command_keeps_internal_pass_after_network_relay(self):
        # The arbiter relays FIFO-read commands to the scheduler over
        # HTTP: the scheduler stamps from_network=True, but the fifo
        # marker preserves the internal pass.
        manager = make_manager(enforce=True)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_local_fifo = True      # set by the FIFO read path
        stamp_network_origin([cmd])     # what the scheduler endpoint does
        self.assertTrue(cmd.from_network)
        self.assertTrue(cmd.from_local_fifo)
        manager.resolve_command(cmd)
        self.assertTrue(manager.add_host_comment.called,
                        'FIFO-relayed command must keep its internal pass')

    def test_network_command_without_marker_still_refused(self):
        # F1d fail-closed unchanged: no fifo marker -> refused.
        manager = make_manager(enforce=True)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        stamp_network_origin([cmd])
        self.assertFalse(cmd.from_local_fifo)
        manager.resolve_command(cmd)
        self.assertFalse(manager.add_host_comment.called)

    def test_stamp_preserves_fifo_marker_and_sets_network(self):
        cmd = ExternalCommand('[123] X;h;1;a;c')
        cmd.from_local_fifo = True
        stamp_network_origin([cmd])
        self.assertTrue(cmd.from_network)
        self.assertTrue(cmd.from_local_fifo)

    def test_local_command_without_markers_keeps_pass(self):
        manager = make_manager(enforce=True)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        manager.resolve_command(cmd)
        self.assertTrue(manager.add_host_comment.called)

    def test_from_local_fifo_survives_pickle_roundtrip(self):
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_local_fifo = True
        back = deserialize(serialize([cmd]))[0]
        self.assertTrue(back.from_local_fifo)


if __name__ == '__main__':
    unittest.main()
