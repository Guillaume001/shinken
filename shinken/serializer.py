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



import io
import traceback
import zlib
import pickle
from shinken.safepickle import SafeUnpickler


class SerializeError(Exception):
    pass


def serialize(obj):
    """
    Serializes an object to be sent through an HTTP request, for instance

    :param mixed obj: The object to serialize
    :rtype: bytes
    :terun: The serialized object
    """
    try:
        return zlib.compress(pickle.dumps(obj, pickle.HIGHEST_PROTOCOL))
    except pickle.PickleError as e:
        logger.error("Failed to serialize object: %s", e)
        logger.error(traceback.format_exc())
        raise SerializeError(e)


def deserialize(payload, allowed_classes=None):
    """
    Deserializes an object got from an HTTP request, for instance

    :param bytes payload: The payload to deserialize
    :param allowed_classes: optional set of (module, class) tuples
    restricting the deserializable classes (PICKLE_SAFE conditioning:
    reduced set by default on HTTP endpoints, full set only on
    authenticated put_conf). None keeps the full whitelist.
    :rtype: bytes
    :terun: The serialized object
    """
    try:
        if hasattr(payload, 'read'):
            raw = zlib.decompress(payload.read())
        else:
            raw = zlib.decompress(payload)
        return SafeUnpickler(io.BytesIO(raw),
                             allowed_classes=allowed_classes).load()
    except pickle.PickleError as e:
        logger.error("Failed to serialize payload: %s", e)
        logger.error(traceback.format_exc())
        raise SerializeError(e)
