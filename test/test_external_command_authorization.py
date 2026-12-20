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


def make_dispatcher_manager(enforce=True, contacts=None):
    """ExternalCommandManager in dispatcher (arbiter) mode, with one fake
    configuration assigned to a fake scheduler.

    Returns (manager, sched) where sched.external_commands collects what
    the arbiter dispatches -- this is the side effect that used to happen
    BEFORE the authorization check (the bypass).
    """
    sched = SimpleNamespace(external_commands=[], get_name=lambda: 'sched-master')
    cfg = SimpleNamespace(
        hosts=SimpleNamespace(
            find_by_name=lambda name: object() if name == 'localhost' else None),
        is_assigned=True,
        assigned_to=sched,
    )
    conf = SimpleNamespace(
        hosts=None, services=None, hostgroups=None, commands=None,
        servicegroups=None, contactgroups=None, timeperiods=None,
        contacts=contacts or FakeContacts({}),
        command_file=os.path.join(tempfile.mkdtemp(), 'nagios.cmd'),
        log_external_commands=False,
        enforce_command_authorization=enforce,
        confs={'cfg': cfg},
    )
    manager = ExternalCommandManager(conf, 'dispatcher')
    return manager, sched


class TestDispatcherDispatchAuthorization(unittest.TestCase):
    """Bug B regression tests: on the dispatcher path the authorization
    check MUST happen before the dispatch side effect, and the author must
    travel to the scheduler inside the ExternalCommand object."""

    def test_refused_command_is_not_dispatched(self):
        contacts = FakeContacts({'guest': SimpleNamespace(
            can_submit_commands=False, is_admin=False)})
        manager, sched = make_dispatcher_manager(enforce=True, contacts=contacts)
        manager.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;guest;hi', author='guest'))
        self.assertEqual([], sched.external_commands,
                         'a refused command must NOT reach the scheduler queue '
                         '(check must run before the dispatch side effect)')

    def test_allowed_command_is_dispatched_with_author(self):
        contacts = FakeContacts({'admin': SimpleNamespace(
            can_submit_commands=False, is_admin=True)})
        manager, sched = make_dispatcher_manager(enforce=True, contacts=contacts)
        manager.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;admin;hi', author='admin'))
        self.assertEqual(1, len(sched.external_commands))
        queued = sched.external_commands[0]
        self.assertIsInstance(queued, ExternalCommand,
                              'the dispatcher must queue the ExternalCommand '
                              'object, not the raw string')
        self.assertEqual('admin', queued.author,
                         'the submitter identity must travel to the scheduler')

    def test_unknown_author_is_not_dispatched(self):
        manager, sched = make_dispatcher_manager(
            enforce=True, contacts=FakeContacts({}))
        manager.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;ghost;hi', author='ghost'))
        self.assertEqual([], sched.external_commands,
                         'unknown authors are refused fail-closed')

    def test_internal_command_without_author_is_dispatched(self):
        manager, sched = make_dispatcher_manager(
            enforce=True, contacts=FakeContacts({}))
        manager.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;root;hi'))
        self.assertEqual(1, len(sched.external_commands),
                         'internal/system commands (author=None) always pass')

    def test_enforce_disabled_dispatches_any_author(self):
        contacts = FakeContacts({'guest': SimpleNamespace(
            can_submit_commands=False, is_admin=False)})
        manager, sched = make_dispatcher_manager(enforce=False, contacts=contacts)
        manager.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;guest;hi', author='guest'))
        self.assertEqual(1, len(sched.external_commands),
                         'enforce_command_authorization=False keeps the '
                         'historical behavior')


class TestSchedulerRunExternalCommand(unittest.TestCase):
    """The scheduler must not rebuild ExternalCommand objects from strings:
    rebuilding dropped the author and made the authorization check treat
    dispatched commands as internal (bypass)."""

    def _fake_scheduler(self, manager):
        return SimpleNamespace(external_command=manager)

    def test_object_command_keeps_its_identity_and_author(self):
        from shinken.scheduler import Scheduler
        contacts = FakeContacts({'admin': SimpleNamespace(
            can_submit_commands=False, is_admin=True)})
        manager = make_manager(enforce=True, contacts=contacts)
        fake = self._fake_scheduler(manager)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;localhost;1;admin;hi',
                              author='admin')
        Scheduler.run_external_command(fake, cmd)
        self.assertTrue(manager.add_host_comment.called)
        # the very same object was resolved (author preserved)
        resolved = manager.get_command_and_args.call_args[0][1]
        self.assertIs(cmd, resolved)
        self.assertEqual('admin', resolved.author)

    def test_dispatched_guest_command_is_refused_by_scheduler(self):
        """Full dispatcher -> scheduler path: a command submitted by a
        contact without rights must be refused at BOTH ends."""
        from shinken.scheduler import Scheduler
        contacts = FakeContacts({
            'guest': SimpleNamespace(can_submit_commands=False, is_admin=False),
            'admin': SimpleNamespace(can_submit_commands=False, is_admin=True),
        })
        # Arbiter side: only the admin command gets queued.
        dispatcher, sched = make_dispatcher_manager(enforce=True, contacts=contacts)
        dispatcher.resolve_command(ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;guest;hi', author='guest'))
        dispatcher.resolve_command(ExternalCommand(
            '[124] ADD_HOST_COMMENT;localhost;1;admin;hi', author='admin'))
        self.assertEqual(1, len(sched.external_commands))
        # Scheduler side: run what the arbiter dispatched.
        manager = make_manager(enforce=True, contacts=contacts)
        fake = self._fake_scheduler(manager)
        for cmd in sched.external_commands:
            Scheduler.run_external_command(fake, cmd)
        self.assertTrue(manager.add_host_comment.called,
                        'the admin command must be executed by the scheduler')
        resolved = manager.get_command_and_args.call_args[0][1]
        self.assertEqual('admin', resolved.author)

    def test_scheduler_refuses_guest_object_even_if_queued(self):
        """Defense in depth: even if a guest command somehow reaches the
        scheduler queue as an object (receiver path, older arbiter), the
        scheduler refuses it because the author travelled with it."""
        from shinken.scheduler import Scheduler
        contacts = FakeContacts({'guest': SimpleNamespace(
            can_submit_commands=False, is_admin=False)})
        manager = make_manager(enforce=True, contacts=contacts)
        fake = self._fake_scheduler(manager)
        Scheduler.run_external_command(fake, ExternalCommand(
            '[123] ADD_HOST_COMMENT;localhost;1;guest;hi', author='guest'))
        self.assertFalse(manager.add_host_comment.called,
                         'the scheduler must refuse a command whose author '
                         'has no submission rights')
        self.assertFalse(manager.get_command_and_args.called)

    def test_legacy_string_command_is_treated_as_internal(self):
        """Raw strings (command FIFO, legacy callers) have no author: they
        are internal commands and always pass -- the FIFO itself is
        protected by its 0660 permissions."""
        from shinken.scheduler import Scheduler
        manager = make_manager(enforce=True, contacts=FakeContacts({}))
        fake = self._fake_scheduler(manager)
        Scheduler.run_external_command(
            fake, '[123] ADD_HOST_COMMENT;localhost;1;root;hi')
        self.assertTrue(manager.add_host_comment.called)
        resolved = manager.get_command_and_args.call_args[0][1]
        self.assertIsNone(resolved.author)


class TestNetworkOriginFailClosed(unittest.TestCase):
    """Audit bypass fix: a command received from the NETWORK without an
    explicit author must not be treated as an internal/system command
    (it used to sail through enforce_command_authorization). Local
    core-generated commands keep their internal pass."""

    def test_network_command_without_author_is_refused(self):
        manager = make_manager(enforce=True, contacts=FakeContacts({}))
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = True
        manager.resolve_command(cmd)
        self.assertFalse(manager.add_host_comment.called,
                         'network command without author must be refused')
        self.assertFalse(manager.get_command_and_args.called,
                         'the check must run before any side effect')

    def test_network_command_without_author_passes_when_enforce_off(self):
        # The fail-closed is gated on enforce_command_authorization,
        # like every other authorization check.
        manager = make_manager(enforce=False, contacts=FakeContacts({}))
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = True
        manager.resolve_command(cmd)
        self.assertTrue(manager.add_host_comment.called)

    def test_local_internal_command_keeps_its_pass(self):
        manager = make_manager(enforce=True, contacts=FakeContacts({}))
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        self.assertFalse(cmd.from_network)
        manager.resolve_command(cmd)
        self.assertTrue(manager.add_host_comment.called,
                        'local core-generated commands keep their pass')

    def test_network_command_with_authorized_author_passes(self):
        contacts = FakeContacts({'admin': SimpleNamespace(
            can_submit_commands=False, is_admin=True)})
        manager = make_manager(enforce=True, contacts=contacts)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;admin;c',
                              author='admin')
        cmd.from_network = True
        manager.resolve_command(cmd)
        self.assertTrue(manager.add_host_comment.called)

    def test_network_command_with_unauthorized_author_is_refused(self):
        contacts = FakeContacts({'guest': SimpleNamespace(
            can_submit_commands=False, is_admin=False)})
        manager = make_manager(enforce=True, contacts=contacts)
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;guest;c',
                              author='guest')
        cmd.from_network = True
        manager.resolve_command(cmd)
        self.assertFalse(manager.add_host_comment.called)

    def test_from_network_survives_pickle_roundtrip(self):
        from shinken.serializer import serialize, deserialize
        cmd = ExternalCommand('[123] ADD_HOST_COMMENT;h;1;a;c')
        cmd.from_network = True
        back = deserialize(serialize([cmd]))[0]
        self.assertTrue(back.from_network)
        # Old pickled commands (no attribute) default to local.
        legacy = ExternalCommand('[124] SCHEDULE_HOST_CHECK;h;124')
        del legacy.from_network
        back2 = deserialize(serialize([legacy]))[0]
        self.assertFalse(getattr(back2, 'from_network', False))


if __name__ == '__main__':
    unittest.main()
