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
import os
import traceback
import zlib
import pickle
from shinken.safepickle import SafeUnpickler

# NOTE: shinken.log cannot be imported at module level here (circular:
# shinken.log -> shinken.brok -> shinken.serializer). The logger is bound
# lazily on first use. This also fixes a latent NameError: the error paths
# below referenced `logger` without any import.
logger = None


def _log():
    global logger
    if logger is None:
        from shinken.log import logger as _logger
        logger = _logger
    return logger

# G2 step 3 escape hatch: when SHINKEN_DESERIALIZE_AUDIT_ONLY=1 is set in
# the environment, per-flow class restrictions (allowed_classes) are
# enforced in AUDIT-ONLY mode -- unexpected classes are logged (WARNING)
# and allowed instead of raising, so a too-strict whitelist is detected
# without breaking the flow. The global PICKLE_SAFE whitelist is NEVER
# relaxed. Read once at import; tests can flip the module attribute.
AUDIT_ONLY = os.environ.get('SHINKEN_DESERIALIZE_AUDIT_ONLY', '0') == '1'

# flow name -> frozenset of (module, class) already reported, so the
# audit logs each newly encountered class ONCE (INFO) instead of flooding
# the logs on every poll cycle.
_AUDIT_SEEN = {}


def _audit_report(flow, classes):
    """Report the classes encountered on a flow: WARNING the first time
    a class is seen on that flow (visible at the default log_level=WARNING
    of the daemons, and bounded: one line per class per flow per daemon
    lifetime), DEBUG on subsequent identical flows (no log flood on poll
    cycles)."""
    seen = _AUDIT_SEEN.get(flow, frozenset())
    new = classes - seen
    if new:
        _AUDIT_SEEN[flow] = seen | classes
        _log().warning(
            'Deserialize audit [%s]: new class(es) encountered: %s '
            '(all classes seen on this flow so far: %s)',
            flow,
            ', '.join(sorted('%s/%s' % c for c in new)),
            ', '.join(sorted('%s/%s' % c for c in _AUDIT_SEEN[flow])) or '-')
    else:
        _log().debug('Deserialize audit [%s]: %d class(es): %s', flow,
                     len(classes),
                     ', '.join(sorted('%s/%s' % c for c in classes)) or '-')


class SerializeError(Exception):
    pass


# G2 step 3 (phase 2): minimal per-flow deserialization whitelists,
# based on the REAL inventory collected in audit mode (phase 1) on a
# live container stack:
# - get_checks (satellite pulls action shells from its scheduler):
#   inventory saw shinken.check/Check; the scheduler endpoint
#   (get_to_run_checks) also returns copy_shell() of Notification and
#   EventHandler objects when do_actions is set (reactionners), so all
#   three action shell classes are allowed.
# - get_returns (scheduler pulls executed shells from PASSIVE
#   satellites): same action shell classes (the executed
#   Check/EventHandler/Notification objects come back).
# - get_broks (broker pulls broks from schedulers): inventory saw
#   builtins/object, shinken.brok/Brok and the initial-configuration
#   brok payload classes (commandcall, dateranges, escalation,
#   notificationway, timeperiod). The FIRST inventory missed the
#   classes that only appear once comments/downtimes exist: the host
#   update-status brok carries the Comment/Downtime/ContactDowntime
#   objects -- caught live in container validation (the broker
#   refused those broks and livestatus went stale for the commented
#   host). The set below is the COMPLETE inventory, collected with
#   comments, downtimes, contact downtimes and acknowledgements
#   exercised in audit-only mode.
# Any class outside these sets is REFUSED (ValueError) unless the
# SHINKEN_DESERIALIZE_AUDIT_ONLY=1 escape hatch is set, in which case
# it is logged (WARNING) and allowed -- so a too-strict whitelist is
# detected without breaking the flow.
ACTION_SHELL_CLASSES = frozenset([
    ('shinken.check', 'Check'),
    ('shinken.eventhandler', 'EventHandler'),
    ('shinken.notification', 'Notification'),
])

GET_CHECKS_CLASSES = ACTION_SHELL_CLASSES
GET_RETURNS_CLASSES = ACTION_SHELL_CLASSES
GET_BROKS_CLASSES = frozenset([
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
])

FLOW_CLASS_SETS = {
    'get_checks': GET_CHECKS_CLASSES,
    'get_returns': GET_RETURNS_CLASSES,
    'get_broks': GET_BROKS_CLASSES,
}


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
        _log().error("Failed to serialize object: %s", e)
        _log().error(traceback.format_exc())
        raise SerializeError(e)


def deserialize(payload, allowed_classes=None, audit_flow=None):
    """
    Deserializes an object got from an HTTP request, for instance

    :param bytes payload: The payload to deserialize
    :param allowed_classes: optional set of (module, class) tuples
    restricting the deserializable classes (PICKLE_SAFE conditioning:
    reduced set by default on HTTP endpoints, full set only on
    authenticated put_conf). None keeps the full whitelist.
    :param audit_flow: optional flow name enabling the G2 step 3 audit
    mode: every class encountered during deserialization is collected
    and reported (INFO on first sight per flow, DEBUG otherwise)
    WITHOUT changing the blocking behavior.
    :rtype: bytes
    :terun: The serialized object
    """
    audit = set() if audit_flow else None
    try:
        if hasattr(payload, 'read'):
            raw = zlib.decompress(payload.read())
        else:
            raw = zlib.decompress(payload)
        obj = SafeUnpickler(io.BytesIO(raw),
                            allowed_classes=allowed_classes,
                            audit=audit,
                            audit_only=AUDIT_ONLY).load()
    except pickle.PickleError as e:
        _log().error("Failed to serialize payload: %s", e)
        _log().error(traceback.format_exc())
        raise SerializeError(e)
    if audit_flow:
        _audit_report(audit_flow, audit)
    return obj


def deserialize_flow(payload, flow):
    """Deserialize the payload of a known client flow with its minimal
    per-flow whitelist (G2 step 3 phase 2) and audit reporting.

    Flows without a registered class set keep the full PICKLE_SAFE
    whitelist (allowed_classes=None).
    """
    return deserialize(payload,
                       allowed_classes=FLOW_CLASS_SETS.get(flow),
                       audit_flow=flow)
