#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Regression tests for the arbiter get_objects_properties endpoint
(security audit finding "arbiter-get-objects_properties-attribute-read"):

- only whitelisted tables (hosts, services, contacts, commands,
  hostgroups, servicegroups) can be dumped; any other conf attribute
  read (triggers, topology, __dict__, ...) is refused with 403;
- 'password' is NEVER present in a dump, even with the opt-in flag;
- 'command_line' / 'code_src' are masked by default and only re-exposed
  when the admin sets expose_sensitive_object_properties=1;
- the endpoint returns a dict {'objects': [...]} (a bare list was not
  serializable by bottle and answered 500 to everyone).

Run like the other tests: cd test && python test_arbiter_objects_properties.py
"""

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.daemons.arbiterdaemon import IForArbiter


class FakeObj(object):
    """Minimal object with a properties dict, like shinken Items."""

    properties = {
        'host_name': None,
        'password': None,
        'command_line': None,
        'code_src': None,
    }

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def make_interface(objects, expose_sensitive=False):
    conf = SimpleNamespace(
        hosts=objects,
        expose_sensitive_object_properties=expose_sensitive,
    )
    app = SimpleNamespace(conf=conf)
    return IForArbiter(app)


class TestArbiterObjectsProperties(unittest.TestCase):

    def test_allowed_table_returns_dict_with_objects_key(self):
        iface = make_interface([FakeObj(host_name='server1')])
        result = iface.get_objects_properties('hosts')
        self.assertIsInstance(result, dict)
        self.assertIn('objects', result)
        self.assertEqual('server1', result['objects'][0]['host_name'])

    def test_empty_table_returns_empty_objects(self):
        iface = make_interface([])
        result = iface.get_objects_properties('hosts')
        self.assertEqual({'objects': []}, result)

    def test_non_whitelisted_table_refused_403(self):
        iface = make_interface([FakeObj(host_name='server1')])
        for table in ('triggers', 'servicedependencies', 'realms',
                      '__dict__', 'modules', 'config'):
            with self.assertRaises(bottle.HTTPError) as ctx:
                iface.get_objects_properties(table)
            self.assertEqual(403, ctx.exception.status_code)

    def test_password_never_dumped_even_with_opt_in(self):
        obj = FakeObj(host_name='server1', password='s3cret')
        # Default
        iface = make_interface([obj], expose_sensitive=False)
        result = iface.get_objects_properties('hosts')
        self.assertNotIn('password', result['objects'][0])
        # Opt-in enabled: password stays hidden
        iface = make_interface([obj], expose_sensitive=True)
        result = iface.get_objects_properties('hosts')
        self.assertNotIn('password', result['objects'][0])

    def test_sensitive_fields_masked_by_default(self):
        obj = FakeObj(host_name='server1',
                      command_line='/usr/lib64/nagios/plugins/check_ping -H $HOSTADDRESS$',
                      code_src='open("/tmp/pwn", "w")')
        iface = make_interface([obj], expose_sensitive=False)
        result = iface.get_objects_properties('hosts')
        dumped = result['objects'][0]
        self.assertNotIn('command_line', dumped)
        self.assertNotIn('code_src', dumped)
        self.assertEqual('server1', dumped['host_name'])

    def test_sensitive_fields_exposed_with_opt_in(self):
        obj = FakeObj(host_name='server1',
                      command_line='/usr/lib64/nagios/plugins/check_ping',
                      code_src='print(1)')
        iface = make_interface([obj], expose_sensitive=True)
        result = iface.get_objects_properties('hosts')
        dumped = result['objects'][0]
        self.assertEqual('/usr/lib64/nagios/plugins/check_ping', dumped['command_line'])
        self.assertEqual('print(1)', dumped['code_src'])
        # password still hidden even with opt-in
        self.assertNotIn('password', dumped)


if __name__ == '__main__':
    unittest.main()
