#!/usr/bin/env python3

# -*- coding: utf-8 -*-

# Copyright (C) 2009-2014:
#    Gabes Jean, naparuba@gmail.com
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

"""Dummy scheduler module: example for the retention phase.

Loaded by ModulesManager as a "very-new-style" module: the properties
dict and the get_instance factory live directly in the package
__init__.py.
"""

from shinken.basemodule import BaseModule
from shinken.log import logger

properties = {
    'daemons': ['scheduler'],
    'type': 'dummy_scheduler',
    'external': False,
    'phases': ['retention'],
}


def get_instance(mod_conf):
    """Called by the modules manager to get a module instance.

    Demonstrates passing extra arguments to the module constructor.
    """
    logger.info("[Dummy Scheduler] Get a Dummy scheduler module for plugin %s",
                mod_conf.get_name())
    return DummyScheduler(mod_conf, foo="bar")


class DummyScheduler(BaseModule):
    """Example scheduler module, active in the retention phase."""

    def __init__(self, mod_conf, foo=None):
        super().__init__(mod_conf)
        self.myfoo = foo

    # Called by Scheduler to say 'let's prepare yourself guy'
    def init(self):
        logger.info("[Dummy Scheduler] Initialization of the dummy scheduler module")

    # Ok, main function that is called in the retention creation pass
    def update_retention_objects(self, sched, log_mgr):
        logger.info("[Dummy Scheduler] Asking me to update the retention objects")

    # Should return if it succeed in the retention load or not
    def load_retention_objects(self, sched, log_mgr):
        logger.info("[Dummy Scheduler] Asking me to load the retention objects")
        return False
