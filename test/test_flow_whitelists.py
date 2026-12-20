#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tests for the G2 step 3 phase 2 per-flow deserialization whitelists
(get_checks / get_returns / get_broks), based on the real inventory
collected in audit mode on a live container stack.

- every inventoried class of a flow passes through deserialize_flow;
- an unexpected class (Trigger -- code-bearing) is REFUSED (ValueError)
  with the enforcing default;
- the SHINKEN_DESERIALIZE_AUDIT_ONLY escape hatch (serializer.AUDIT_ONLY)
  logs (WARNING) and allows the unexpected class instead of breaking
  the flow -- and never relaxes the global PICKLE_SAFE whitelist;
- flows without a registered set keep the full whitelist;
- every allowed class of every flow set is part of the global
  PICKLE_SAFE whitelist (sanity).

Run like the other tests: cd test && python test_flow_whitelists.py
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken import serializer
from shinken.serializer import (serialize, deserialize_flow,
                                 FLOW_CLASS_SETS, GET_CHECKS_CLASSES,
                                 GET_RETURNS_CLASSES, GET_BROKS_CLASSES)
from shinken.safepickle import PICKLE_SAFE
from shinken.check import Check
from shinken.eventhandler import EventHandler
from shinken.notification import Notification
from shinken.objects.trigger import Trigger


def bare(cls, **attrs):
    """Instance without calling __init__ (pickle only needs the class
    and its state -- same trick as the action shell test helpers).
    Uses setattr because some classes (CommandCall) use __slots__."""
    obj = cls.__new__(cls)
    for key, value in attrs.items():
        setattr(obj, key, value)
    return obj


def make_check_shell():
    a = Check('', '', '', '', '', id=1)
    a.command = '/usr/lib64/nagios/plugins/check_dummy 0 "ok"'
    a.status = 'scheduled'
    return a


def make_trigger():
    return Trigger({'trigger_name': 'x', 'code_src': 'pass'})


class LogCapture(object):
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

    def messages(self, levelname=None, contains=None):
        out = []
        for r in self.records:
            if levelname and r.levelname != levelname:
                continue
            msg = r.getMessage()
            if contains and contains not in msg:
                continue
            out.append(msg)
        return out


# The inventoried get_broks payload classes (container inventory,
# completed with comments/downtimes/contact-downtimes/acknowledgements
# exercised -- the first inventory missed them because none existed
# during the collection window).
BROK_INVENTORY_CLASSES = [
    ('builtins', 'object'),
    ('shinken.brok', 'Brok'),
    ('shinken.commandcall', 'CommandCall'),
    ('shinken.comment', 'Comment'),
    ('shinken.contactdowntime', 'ContactDowntime'),
    ('shinken.daterange', 'MonthDateDaterange'),
    ('shinken.daterange', 'MonthWeekDayDaterange'),
    ('shinken.daterange', 'StandardDaterange'),
    ('shinken.daterange', 'Timerange'),
    ('shinken.downtime', 'Downtime'),
    ('shinken.objects.escalation', 'Escalation'),
    ('shinken.objects.notificationway', 'NotificationWay'),
    ('shinken.objects.timeperiod', 'Timeperiod'),
]


def import_class(module, name):
    __import__(module)
    return getattr(sys.modules[module], name)


class TestFlowWhitelists(unittest.TestCase):

    def setUp(self):
        serializer._AUDIT_SEEN.clear()
        self._old_audit_only = serializer.AUDIT_ONLY
        serializer.AUDIT_ONLY = False

    def tearDown(self):
        serializer.AUDIT_ONLY = self._old_audit_only
        serializer._AUDIT_SEEN.clear()

    def test_every_allowed_class_is_in_pickle_safe(self):
        for flow, classes in FLOW_CLASS_SETS.items():
            for (module, name) in classes:
                self.assertIn(module, PICKLE_SAFE, (flow, module))
                self.assertIn(name, PICKLE_SAFE[module], (flow, module, name))

    def test_get_checks_accepts_action_shells(self):
        payload = serialize([make_check_shell(),
                             bare(EventHandler, command='/bin/true'),
                             bare(Notification, command='/bin/true')])
        back = deserialize_flow(payload, 'get_checks')
        self.assertEqual(3, len(back))

    def test_get_returns_accepts_action_shells(self):
        payload = serialize([make_check_shell(),
                             bare(EventHandler, command='/bin/true')])
        back = deserialize_flow(payload, 'get_returns')
        self.assertEqual(2, len(back))

    def test_get_broks_accepts_inventoried_classes(self):
        import time as _time
        from shinken.comment import Comment
        from shinken.downtime import Downtime
        from shinken.contactdowntime import ContactDowntime

        class FakeRef(object):
            """Minimal ref for Downtime.__init__ (add_automatic_comment
            reads ref.my_type / ref.add_comment). ref is NOT pickled
            (not in properties -- confirmed by the container inventory
            which never saw shinken.objects.host/Host)."""
            my_type = 'host'

            def add_comment(self, c):
                pass

        now = int(_time.time())
        objs = [object()]  # builtins/object
        for (module, name) in BROK_INVENTORY_CLASSES[1:]:
            cls = import_class(module, name)
            if name == 'CommandCall':
                # CommandCall.__getstate__ reads id/command/call
                # attributes directly.
                objs.append(bare(cls, id=1, command='', call='x'))
            elif name == 'Comment':
                # Real constructor: __getstate__ walks properties and
                # would miss attributes on a bare instance. ref is not
                # pickled (not in properties) -- None is safe.
                objs.append(Comment(None, 1, 'author', 'text',
                                    1, 1, 1, False, 0))
            elif name == 'Downtime':
                objs.append(Downtime(FakeRef(), now, now + 3600, 1, 0,
                                     3600, 'author', 'text'))
            elif name == 'ContactDowntime':
                objs.append(ContactDowntime(None, now, now + 3600,
                                            'author', 'text'))
            else:
                objs.append(bare(cls))
        payload = serialize(objs)
        back = deserialize_flow(payload, 'get_broks')
        self.assertEqual(len(objs), len(back))

    def test_unexpected_class_refused_enforcing_default(self):
        for flow in ('get_checks', 'get_returns', 'get_broks'):
            payload = serialize([make_trigger()])
            with self.assertRaises(ValueError, msg=flow):
                deserialize_flow(payload, flow)

    def test_audit_only_escape_hatch_logs_and_allows(self):
        serializer.AUDIT_ONLY = True
        for flow in ('get_checks', 'get_returns', 'get_broks'):
            payload = serialize([make_trigger()])
            with LogCapture() as logs:
                back = deserialize_flow(payload, flow)
            self.assertEqual('x', back[0].trigger_name, flow)
            warnings = logs.messages(levelname='WARNING',
                                     contains='audit-only')
            self.assertTrue(warnings, flow)

    def test_audit_only_never_relaxes_pickle_safe(self):
        serializer.AUDIT_ONLY = True

        class Evil(object):
            def __reduce__(self):
                return (eval, ('1+1',))
        payload = serialize([Evil()])
        with self.assertRaises(Exception):
            deserialize_flow(payload, 'get_broks')

    def test_unknown_flow_keeps_full_whitelist(self):
        payload = serialize([make_trigger()])
        back = deserialize_flow(payload, 'some_future_flow')
        self.assertEqual('x', back[0].trigger_name)

    def test_flow_sets_are_the_documented_ones(self):
        self.assertEqual(GET_CHECKS_CLASSES, GET_RETURNS_CLASSES)
        self.assertIn(('shinken.check', 'Check'), GET_CHECKS_CLASSES)
        self.assertIn(('shinken.eventhandler', 'EventHandler'),
                      GET_CHECKS_CLASSES)
        self.assertIn(('shinken.notification', 'Notification'),
                      GET_CHECKS_CLASSES)
        self.assertIn(('shinken.brok', 'Brok'), GET_BROKS_CLASSES)


if __name__ == '__main__':
    unittest.main()
