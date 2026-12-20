#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tests for the G2 step 3 deserialization AUDIT mode (phase 1: inventory
without blocking) and its audit-only escape hatch (phase 2 enabler).

- deserialize(payload, audit_flow='...') collects every class encountered
  and reports them: WARNING the first time a class is seen on a flow, DEBUG
  on subsequent identical flows (no log flood on poll cycles);
- the blocking behavior is UNCHANGED by the audit mode (full whitelist
  still applies when allowed_classes is None);
- AUDIT_ONLY escape hatch (env SHINKEN_DESERIALIZE_AUDIT_ONLY=1): with a
  per-flow allowed_classes restriction, an unexpected class is logged
  (WARNING) and ALLOWED instead of raising; the global PICKLE_SAFE
  whitelist is never relaxed.

Run like the other tests: cd test && python test_deserialize_audit.py
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken import serializer
from shinken.serializer import serialize, deserialize, SerializeError
from shinken.external_command import ExternalCommand
from shinken.check import Check
from shinken.objects.trigger import Trigger
from shinken.safepickle import PICKLE_SAFE_REDUCED


class LogCapture(object):
    """Capture shinken logger records (lowers the logger level so INFO
    and DEBUG records are emitted too)."""

    def __init__(self):
        self.records = []
        from shinken.log import logger as shinken_logger
        self._logger = shinken_logger
        self._old_level = shinken_logger.level
        self._handler = logging.Handler()
        self._handler.emit = lambda record: self.records.append(record)

    def __enter__(self):
        self._logger.setLevel(logging.DEBUG)
        self._logger.addHandler(self._handler)
        return self

    def __exit__(self, *args):
        self._logger.removeHandler(self._handler)
        self._logger.setLevel(self._old_level)

    def messages(self, level=None, needle=None):
        out = []
        for r in self.records:
            if level is not None and r.levelname != level:
                continue
            msg = r.getMessage()
            if needle is not None and needle not in msg:
                continue
            out.append(msg)
        return out


def make_check_shell():
    a = Check('', '', '', '', '', id=1)
    a.command = '/usr/lib64/nagios/plugins/check_dummy 0 "ok"'
    a.status = 'scheduled'
    return a


class TestDeserializeAuditMode(unittest.TestCase):

    def setUp(self):
        serializer._AUDIT_SEEN.clear()
        self._old_audit_only = serializer.AUDIT_ONLY
        serializer.AUDIT_ONLY = False

    def tearDown(self):
        serializer.AUDIT_ONLY = self._old_audit_only
        serializer._AUDIT_SEEN.clear()

    def test_audit_collects_classes_without_blocking(self):
        payload = serialize([make_check_shell(), ExternalCommand('[1] X;y')])
        with LogCapture() as logs:
            back = deserialize(payload, audit_flow='get_checks')
        # Behavior unchanged: everything deserializes.
        self.assertEqual(2, len(back))
        infos = logs.messages(level='WARNING', needle='Deserialize audit [get_checks]')
        self.assertEqual(1, len(infos), 'first sight must be reported once (WARNING)')
        self.assertIn('shinken.check/Check', infos[0])
        self.assertIn('shinken.external_command/ExternalCommand', infos[0])

    def test_audit_reports_new_classes_only_once(self):
        payload = serialize([make_check_shell()])
        with LogCapture() as logs:
            deserialize(payload, audit_flow='get_checks')
            deserialize(payload, audit_flow='get_checks')
            deserialize(payload, audit_flow='get_checks')
        infos = logs.messages(level='WARNING', needle='Deserialize audit')
        self.assertEqual(1, len(infos),
                         'identical flows must not flood the logs (WARNING once)')
        debugs = logs.messages(level='DEBUG', needle='Deserialize audit')
        self.assertEqual(2, len(debugs))

    def test_audit_distinct_flows_tracked_separately(self):
        payload = serialize([make_check_shell()])
        with LogCapture() as logs:
            deserialize(payload, audit_flow='get_checks')
            deserialize(payload, audit_flow='get_returns')
        infos = logs.messages(level='WARNING', needle='Deserialize audit')
        self.assertEqual(2, len(infos))
        self.assertIn('[get_checks]', infos[0])
        self.assertIn('[get_returns]', infos[1])

    def test_audit_mode_keeps_full_whitelist_blocking(self):
        # A class outside PICKLE_SAFE is still refused with audit on.
        class Evil(object):
            def __reduce__(self):
                return (eval, ('1+1',))
        payload = serialize([Evil()])
        with self.assertRaises(Exception):
            deserialize(payload, audit_flow='get_checks')


class TestAuditOnlyEscapeHatch(unittest.TestCase):

    def setUp(self):
        serializer._AUDIT_SEEN.clear()
        self._old_audit_only = serializer.AUDIT_ONLY

    def tearDown(self):
        serializer.AUDIT_ONLY = self._old_audit_only
        serializer._AUDIT_SEEN.clear()

    def test_unexpected_class_refused_when_audit_only_off(self):
        serializer.AUDIT_ONLY = False
        # Trigger is NOT in the reduced set: refused with ValueError.
        payload = serialize([Trigger({'trigger_name': 'x', 'code_src': 'pass'})])
        with self.assertRaises(ValueError):
            deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED,
                        audit_flow='get_checks')

    def test_unexpected_class_allowed_and_logged_when_audit_only_on(self):
        serializer.AUDIT_ONLY = True
        payload = serialize([Trigger({'trigger_name': 'x', 'code_src': 'pass'})])
        with LogCapture() as logs:
            back = deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED,
                               audit_flow='get_checks')
        self.assertEqual('x', back[0].trigger_name,
                         'audit-only must allow the unexpected class')
        warnings = logs.messages(level='WARNING', needle='audit-only')
        self.assertTrue(warnings, 'unexpected class must be logged (WARNING)')
        self.assertIn('shinken.objects.trigger/Trigger', warnings[0])

    def test_audit_only_never_relaxes_pickle_safe(self):
        serializer.AUDIT_ONLY = True

        class Evil(object):
            def __reduce__(self):
                return (eval, ('1+1',))
        payload = serialize([Evil()])
        with self.assertRaises(Exception):
            deserialize(payload, allowed_classes=PICKLE_SAFE_REDUCED,
                        audit_flow='get_checks')

    def test_audit_only_env_var_default(self):
        # The module global is initialized from the environment.
        self.assertFalse(serializer.AUDIT_ONLY,
                         'default must be enforcing (env var unset)')


if __name__ == '__main__':
    unittest.main()
