#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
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



from shinken.serializer import serialize, deserialize
import sys
import io

class Brok(object):
    """A Brok is a piece of information exported by Shinken to the Broker.
    Broker can do whatever he wants with it.
    """
    #__slots__ = ('id', 'type', 'data', 'prepared', 'instance_id')
    id = 0
    my_type = 'brok'

    def __init__(self, _type, data):
        self.type = _type
        self.id = self.__class__.id
        self.__class__.id += 1
        #self.data = serialize(data)
        self.data = data
        #self.prepared = False
        self.prepared = True


    def __str__(self):
        return str(self.__dict__)


    # instance_id is a property so that tagging a brok with an instance_id
    # ALSO injects it into the brok data. This restores the py2 invariant
    # that Brok.prepare() used to establish at consumption time:
    #     self.data['instance_id'] = self.instance_id
    # That injection was lost in the py3 port (8b8a98e5c) when prepare()
    # became a no-op, breaking every consumer that reads data['instance_id']
    # or relies on update_element() propagating it onto regenerated objects
    # (Host/Service.instance_id). The tagging sites are numerous
    # (scheduler.add_Brok, broker/receiver/satellite daemons, ...), so the
    # invariant is enforced here, in a single place.
    # The getter raises AttributeError when the attribute was never set, so
    # getattr(b, 'instance_id', default) and hasattr(b, 'instance_id') keep
    # their current meaning. The value lives in _instance_id so that pickle
    # (used to transport broks) round-trips it through the instance __dict__.
    @property
    def instance_id(self):
        return self._instance_id

    @instance_id.setter
    def instance_id(self, value):
        self._instance_id = value
        if isinstance(self.data, dict):
            self.data['instance_id'] = value


    # We unserialize the data, and if some prop were
    # add after the serialize pass, we integer them in the data
    def prepare(self):
        # It's no more necessary to deseriazie the brok's data, as all broks
        # are already serialized/deserialiazed wthen they are transported.
        # For compatibilty reasons, this method remains.
        # It still re-injects instance_id into the data like py2 did: the
        # instance_id property setter does it at tagging time, and this
        # keeps the method contract for any direct caller.
        if isinstance(self.data, dict) and hasattr(self, 'instance_id'):
            self.data['instance_id'] = self.instance_id

#    def __getstate__(self):
#        # id is not in *_properties
#        res = {'id': self.id}
#        for prop in ("data", "instance_id", "prepared", "type"):
#            if hasattr(self, prop):
#                res[prop] = getattr(self, prop)
#        return res
#
#    def __setstate__(self, state):
#        cls = self.__class__
#
#        for prop in ("id", "data", "instance_id", "prepared", "type"):
#            if prop in state:
#                setattr(self, prop, state[prop])
#
#        # to prevent from duplicating id in comments:
#        if self.id >= cls.id:
#            cls.id = self.id + 1
