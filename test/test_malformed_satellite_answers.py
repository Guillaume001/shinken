#!/usr/bin/env python3
# Copyright (C) 2009-2026:
#    Gabès Jean, gabes.jean@gmail.com
#    Gerhard Lausser, Gerhard.Lausser@consol.de
#    Gregory Starck, g.starck@gmail.com
#    Hartmut Goebel, h.goebel@goebel-consult.de
#
# This file is part of Shinken.
#
# Shinken is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Shinken is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with Shinken.  If not, see <http://www.gnu.org/licenses/>.

"""Regression tests: malformed/forged satellite HTTP answers must never
kill a daemon.

A malformed answer on ``get_running_id`` (e.g. serialized bytes instead of
a float string) used to raise ``ValueError`` out of
``Satellite.do_pynag_con_init`` / ``Broker.do_pynag_con_init``, up to the
catch-all of the daemon ``main()`` which exits as "unrecoverable". The same
applied to ``deserialize()`` failures (``zlib.error``) in
``SatelliteLink.got_conf`` / ``update_managed_list`` on the arbiter side.

All of these must now be caught, logged, and the connection dropped so it
is retried on a later loop turn.
"""

import unittest
from unittest.mock import MagicMock, patch

import __import_shinken  # noqa: F401  (sys.path setup)
del __import_shinken

from shinken.satellite import Satellite
from shinken.daemons.brokerdaemon import Broker
from shinken.objects.satellitelink import SatelliteLink
from shinken.serializer import serialize

# A serialized payload: valid zlib/pickle bytes but NOT a float string.
# This is exactly what a forged get_running_id answer looks like.
GARBAGE = b'x\x9ck`\xad\x9d\xa2\x07\x00\x05f\x01\xc5'

# Not even valid zlib data: deserialize() raises zlib.error on this.
GARBAGE_ZLIB = b'this is definitely not zlib-compressed data'


def make_satellite():
    """Minimal Satellite with one scheduler link, no daemon init."""
    sat = object.__new__(Satellite)
    sat.name = 'poller-master'
    sat.schedulers = {
        0: {
            'name': 'scheduler-master',
            'uri': 'http://127.0.0.1:7768/',
            'running_id': 0,
            'timeout': 3,
            'data_timeout': 120,
            'hard_ssl_name_check': False,
            'active': True,
            'con': None,
            'wait_homerun': [],
            'actions': {},
        }
    }
    return sat


def make_broker():
    """Minimal Broker with one scheduler link, no daemon init."""
    broker = object.__new__(Broker)
    broker.name = 'broker-master'
    link = {
        'name': 'scheduler-master',
        'uri': 'http://127.0.0.1:7768/',
        'running_id': 0,
        'timeout': 3,
        'data_timeout': 120,
        'hard_ssl_name_check': False,
        'active': True,
        'con': None,
        'broks': [],
        'last_connection': 0,
    }
    broker.schedulers = {0: link}
    broker.arbiters = {}
    broker.pollers = {}
    broker.reactionners = {}
    broker.receivers = {}
    return broker


def make_satellite_link(answer):
    """Minimal SatelliteLink whose connection returns ``answer``."""
    link = object.__new__(SatelliteLink)
    link.get_name = lambda: 'test-satellite'
    link.con = MagicMock()
    link.con.get.return_value = answer
    link.managed_confs = {}
    return link


class TestSatelliteMalformedRunningId(unittest.TestCase):

    def test_malformed_running_id_bytes_does_not_crash(self):
        sat = make_satellite()
        with patch('shinken.satellite.HTTPClient') as http_cls:
            http_cls.return_value.get.return_value = GARBAGE
            # Must not raise ValueError
            sat.do_pynag_con_init(0)
        # Connection dropped, will be retried on a later loop turn
        self.assertIsNone(sat.schedulers[0]['con'])

    def test_malformed_running_id_str_does_not_crash(self):
        sat = make_satellite()
        with patch('shinken.satellite.HTTPClient') as http_cls:
            http_cls.return_value.get.return_value = 'not-a-float'
            sat.do_pynag_con_init(0)
        self.assertIsNone(sat.schedulers[0]['con'])

    def test_valid_running_id_still_connects(self):
        sat = make_satellite()
        with patch('shinken.satellite.HTTPClient') as http_cls:
            http_cls.return_value.get.return_value = '1797772940.8422568'
            sat.do_pynag_con_init(0)
        self.assertIsNotNone(sat.schedulers[0]['con'])
        self.assertEqual(sat.schedulers[0]['running_id'], 1797772940.8422568)


class TestBrokerMalformedRunningId(unittest.TestCase):

    def test_malformed_running_id_does_not_crash(self):
        broker = make_broker()
        with patch('shinken.daemons.brokerdaemon.HTTPClient') as http_cls:
            http_cls.return_value.get.return_value = GARBAGE
            # Must not raise ValueError
            broker.do_pynag_con_init(0, type='scheduler')
        self.assertIsNone(broker.schedulers[0]['con'])

    def test_valid_running_id_still_connects(self):
        broker = make_broker()
        with patch('shinken.daemons.brokerdaemon.HTTPClient') as http_cls:
            http_cls.return_value.get.return_value = '1797772940.8422568'
            broker.do_pynag_con_init(0, type='scheduler')
        self.assertIsNotNone(broker.schedulers[0]['con'])
        self.assertEqual(broker.schedulers[0]['running_id'], 1797772940.8422568)


class TestSatelliteLinkMalformedAnswers(unittest.TestCase):

    def test_got_conf_malformed_answer(self):
        link = make_satellite_link(GARBAGE_ZLIB)
        # Must not raise zlib.error / SerializeError
        self.assertFalse(link.got_conf())
        self.assertIsNone(link.con)

    def test_got_conf_wrong_type_answer(self):
        # Valid serialization but not a bool: answered "no conf"
        link = make_satellite_link(serialize({'not': 'a bool'}))
        self.assertFalse(link.got_conf())

    def test_got_conf_valid_answer(self):
        link = make_satellite_link(serialize(True))
        self.assertTrue(link.got_conf())

    def test_update_managed_list_malformed_answer(self):
        link = make_satellite_link(GARBAGE_ZLIB)
        # Must not raise zlib.error / SerializeError
        link.update_managed_list()
        self.assertEqual(link.managed_confs, {})
        self.assertIsNone(link.con)

    def test_update_managed_list_wrong_type_answer(self):
        # Valid serialization but not a dict
        link = make_satellite_link(serialize([1, 2, 3]))
        link.update_managed_list()
        self.assertEqual(link.managed_confs, {})

    def test_update_managed_list_valid_answer(self):
        link = make_satellite_link(serialize({0: 4242}))
        link.update_managed_list()
        self.assertEqual(link.managed_confs, {0: 4242})


if __name__ == '__main__':
    unittest.main()
