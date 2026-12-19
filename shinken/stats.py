#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright (C) 2009-2014:
#     Gabes Jean, naparuba@gmail.com
#     Gerhard Lausser, Gerhard.Lausser@consol.de
#     Gregory Starck, g.starck@gmail.com
#     Hartmut Goebel, h.goebel@goebel-consult.de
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



import threading
import time
import socket
import traceback

from shinken.log import logger


class Stats(object):
    def __init__(self):
        self.name = ''
        self.type = ''
        self.app = None
        # local statsd
        self.statsd_interval = 5
        self.statsd_types = ['system', 'queue', 'perf']
        self.statsd_sock = None
        self.statsd_addr = None
        self.statsd_types = 'system,object,queue,perf'
        self.statsd_pattern = None
        self.name_cache = {}


    def launch_harvester_thread(self):
        self.harvester_thread = threading.Thread(None, target=self.harvester,
                                                 name='stats-harvester')
        self.harvester_thread.daemon = True
        self.harvester_thread.start()

    def register(self, app, name, _type,
                 statsd_host='localhost', statsd_port=8125, statsd_prefix='shinken',
                 statsd_enabled=False, statsd_interval=5, statsd_types=None,
                 statsd_pattern=None):
        self.app = app
        self.name = name
        self.type = _type
        # local statsd part
        self.statsd_host = statsd_host
        self.statsd_port = statsd_port
        self.statsd_prefix = statsd_prefix
        self.statsd_enabled = statsd_enabled
        self.statsd_interval = statsd_interval
        if statsd_types is not None:
            self.statsd_types = [t.strip() for t in statsd_types.split(",") if t.strip()]
        if statsd_pattern is not None:
            self.statsd_pattern = statsd_pattern
        self.name_cache = {}

        if self.statsd_enabled:
            logger.debug('Loading statsd communication with %s:%s.%s',
                         self.statsd_host, self.statsd_port, self.statsd_prefix)
            self.load_statsd()


    # Tells whether statsd is enabled and stats should be sent
    def is_statsd_enabled(self):
        return (self.statsd_sock is not None and
                self.name and
                self.app is not None)


    # Let be crystal clear about why I don't use the statsd lib in python: it's crappy.
    # how guys did you fuck this up to this point? django by default for the conf?? really?...
    # So raw socket are far better here
    def load_statsd(self):
        try:
            self.statsd_addr = (socket.gethostbyname(self.statsd_host), self.statsd_port)
            self.statsd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except (socket.error, socket.gaierror) as exp:
            logger.error('Cannot create statsd socket: %s' % exp)
            return


    # Calculates a complete metric name from prefix or pattern
    # Pattern has precedence on prefix if defined
    # As formatting may involve extra CPU, we cache the calculated metric
    # name to speed next calls.
    def get_metric_name(self, name):
        if name not in self.name_cache:
            if self.statsd_pattern is not None:
                try:
                    self.name_cache[name] = self.statsd_pattern.format(
                        metric=name,
                        name=self.name,
                        service=self.type)
                except Exception as e:
                    logger.error("Failed to build metric name, check your "
                                 "statsd_pattern parameter: %s" % e)
            elif self.prefix:
                self.name_cache[name] = "%s.%s" % (self.statsd_prefix, name)
            else:
                self.name_cache[name] = name
        return self.name_cache[name]


    # Sends a metric to statsd daemon
    def send_metric(self, packet):
        try:
            self.statsd_sock.sendto(packet.encode("utf-8"), self.statsd_addr)
        except (socket.error, socket.gaierror):
            # cannot send? ok not a huge problem here and cannot
            # log because it will be far too verbose :p
            self.load_statsd()


    # Will increment a counter key
    def incr(self, k, v, t):
        if self.statsd_sock and self.name and t in self.statsd_types:
            name = self.get_metric_name(k)
            packet = '%s:%d|c' % (name, v)
            self.send_metric(packet)


    # Will send a gauge value
    def gauge(self, k, v, t):
        if self.statsd_sock and self.name and t in self.statsd_types:
            name = self.get_metric_name(k)
            packet = '%s:%d|g' % (name, v)
            self.send_metric(packet)


    # Will increment a timer key, if None, start at 0
    def timing(self, k, v, t):
        if self.statsd_sock and self.name and t in self.statsd_types:
            name = self.get_metric_name(k)
            # beware, we are sending ms here, v is in s
            packet = '%s:%d|ms' % (name, v * 1000)
            self.send_metric(packet)


    def harvester(self):
        while True:
            try:
                if not self.is_statsd_enabled():
                    time.sleep(self.statsd_interval)
                    continue

                # During daemon config load operation, some attributes may not
                # have been initialized when we query stats_struct, so we
                # ignore AttributeError.
                try:
                    metrics = self.app.get_internal_metrics()
                except AttributeError:
                    time.sleep(self.statsd_interval)
                    continue

                for metric in metrics:
                    name, val, _type = metric
                    self.gauge(name, val, _type)
            except Exception as e:
                logger.error("Harvester: %s", e)
                logger.debug(traceback.format_exc())
            time.sleep(self.statsd_interval)


statsmgr = Stats()
