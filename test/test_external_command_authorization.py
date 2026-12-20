#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for external command authorization (security audit
finding "extcmd-resolve-command-no-author-authz"):

- ExternalCommand carries an optional submitter identity (author);
  None means an internal/system command.
- can_submit_commands / is_admin are now consulted in resolve_command,
  but ONLY when the admin enabled enforce_command_authorization
  (default False, historical behavior preserved) AND an author is
  attached. Internal commands (author=None) always pass.
- Unknown authors are refused (fail-closed).
- The command FIFO creation no longer leaks os.umask(0) to the whole
  process and stays 0660.

Run like the other tests: cd test && python test_external_command_authorization.py
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.external_command import ExternalCommand, ExternalCommandManager


class FakeContacts(object):
    """Minimal contacts collection exposing find_by_name."""

    def __init__(self, mapping):
        self.mapping = mapping

    def find_by_name(self, name):
        return self.mapping.get(name)


def make_manager(enforce=True, contacts=None, pipe_path=None):
    conf = SimpleNamespace(
        hosts=None, services=None, hostgroups=None, commands=None,
        servicegroups=None, contactgroups=None, timeperiods=None,
        contacts=contacts or FakeContacts({}),
        command_file=pipe_path or os.path.join(tempfile.mkdtemp(), 'nagios.cmd'),
        log_external_commands=False,
        enforce_command_authorization=enforce,
    )
    manager = ExternalCommandManager(conf, 'applyer')
    # Spy on the actual command execution
    manager.get_command_and_args = Mock(
        return_value={'global': False, 'c_name': 'add_host_comment', 'args': []})
    manager.add_host_comment = Mock()
    return manager


class TestExternalCommandAuthorization(unittest.TestCase):

    def test_enforcement_enabled_by_default_in_config(self):
        # J hardening wave: the opt-in introduced by the original fix is
        # now ON by default (migration escape hatch: set it to False).
        from shinken.objects.config import Config
        prop = Config.properties['enforce_command_authorization']
        self.assertTrue(prop.default)

    def test_external_command_default_author_is_none(self):
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        self.assertIsNone(cmd.author)
        cmd2 = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john')
        self.assertEqual('john', cmd2.author)

    def test_internal_command_always_allowed(self):
        # author=None: internal/system path, never blocked even with
        # enforcement enabled.
        manager = make_manager(enforce=True)
        manager.resolve_command(ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c'))
        self.assertTrue(manager.add_host_comment.called)

    def test_author_with_can_submit_commands_allowed(self):
        contacts = FakeContacts({
            'john': SimpleNamespace(can_submit_commands=True, is_admin=False),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        manager.resolve_command(
            ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john'))
        self.assertTrue(manager.add_host_comment.called)

    def test_author_with_is_admin_allowed(self):
        contacts = FakeContacts({
            'root': SimpleNamespace(can_submit_commands=False, is_admin=True),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        manager.resolve_command(
            ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='root'))
        self.assertTrue(manager.add_host_comment.called)

    def test_author_without_permission_refused(self):
        contacts = FakeContacts({
            'john': SimpleNamespace(can_submit_commands=False, is_admin=False),
        })
        manager = make_manager(enforce=True, contacts=contacts)
        manager.resolve_command(
            ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john'))
        self.assertFalse(manager.add_host_comment.called)

    def test_unknown_author_refused_fail_closed(self):
        manager = make_manager(enforce=True, contacts=FakeContacts({}))
        manager.resolve_command(
            ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='ghost'))
        self.assertFalse(manager.add_host_comment.called)

    def test_enforcement_disabled_preserves_historical_behavior(self):
        # Default (False): an identified author without permission still
        # passes, exactly like before this fix (compat / migration).
        contacts = FakeContacts({
            'john': SimpleNamespace(can_submit_commands=False, is_admin=False),
        })
        manager = make_manager(enforce=False, contacts=contacts)
        manager.resolve_command(
            ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c', author='john'))
        self.assertTrue(manager.add_host_comment.called)

    def test_fifo_creation_restores_umask_and_mode(self):
        tmpdir = tempfile.mkdtemp()
        pipe_path = os.path.join(tmpdir, 'nagios.cmd')
        manager = make_manager(pipe_path=pipe_path)

        def read_umask():
            current = os.umask(0)
            os.umask(current)
            return current

        before = read_umask()
        try:
            manager.open()
            self.assertEqual(before, read_umask(),
                             'open() must not leak os.umask(0) to the process')
            self.assertTrue(os.path.exists(pipe_path))
            mode = os.stat(pipe_path).st_mode & 0o777
            self.assertEqual(0o660, mode)
        finally:
            if manager.fifo is not None:
                os.close(manager.fifo)


if __name__ == '__main__':
    unittest.main()
