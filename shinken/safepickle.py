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



import sys
import io

# Unpickle but strip and remove all __reduce__ things
# so we don't allow external code to be executed
PICKLE_SAFE = {
    'copy_reg'                                : ['_reconstructor'],
    '__builtin__'                             : ['object', 'set'],
    'builtins'                                : ['object', 'set'],

    # Be sure to white list all we need to pickle.loads so user cannot exploit other modules (like bottle ^^)
    'shinken.acknowledge'                     : ['Acknowledge'],
    'shinken.basemodule'                      : ['BaseModule'],
    'shinken.borg'                            : ['Borg'],
    'shinken.check'                           : ['Check'],
    'shinken.brok'                            : ['Brok'],
    'shinken.commandcall'                     : ['CommandCall'],
    'shinken.comment'                         : ['Comment'],
    'shinken.complexexpression'               : ['ComplexExpressionNode'],
    'shinken.contactdowntime'                 : ['ContactDowntime'],
    'shinken.daterange'                       : ['Timerange',
                                                     'Daterange',
                                                     'CalendarDaterange',
                                                     'StandardDaterange',
                                                     'MonthWeekDayDaterange',
                                                     'MonthDateDaterange',
                                                     'WeekDayDaterange',
                                                     'MonthDayDaterange',
                                                     ],
    'shinken.dependencynode'                  : ['DependencyNode'],
    'shinken.downtime'                        : ['Downtime'],
    'shinken.eventhandler'                    : ['EventHandler'],
    'shinken.external_command'                : ['ExternalCommand'],
    'shinken.graph'                           : ['Graph'],
    'shinken.message'                         : ['Message'],
    'shinken.modulesctx'                      : ['ModulesContext'],
    'shinken.modulesmanager'                  : ['ModulesManager'],
    'shinken.notification'                    : ['Notification'],
    'shinken.objects.command'                 : ['DummyCommand', 'Command', 'Commands'],
    'shinken.objects.arbiterlink'             : ['ArbiterLink', 'ArbiterLinks'],
    'shinken.objects.businessimpactmodulation': ['Businessimpactmodulation', 'Businessimpactmodulations'],
    'shinken.objects.brokerlink'              : ['BrokerLink', 'BrokerLinks'],
    'shinken.objects.checkmodulation'         : ['CheckModulation', 'CheckModulations'],
    'shinken.objects.config'                  : ['Config'],
    'shinken.objects.contact'                 : ['Contact', 'Contacts'],
    'shinken.objects.contactgroup'            : ['Contactgroup', 'Contactgroups'],
    'shinken.objects.escalation'              : ['Escalation', 'Escalations'],
    'shinken.objects.hostdependency'          : ['Hostdependency', 'Hostdependencies'],
    'shinken.objects.host'                    : ['Host', 'Hosts'],
    'shinken.objects.hostescalation'          : ['Hostescalation', 'Hostescalations'],
    'shinken.objects.itemgroup'               : ['Itemgroup', 'Itemgroups'],
    'shinken.objects.hostgroup'               : ['Hostgroup', 'Hostgroups'],
    'shinken.objects.hostextinfo'             : ['HostExtInfo', 'HostsExtInfo'],
    'shinken.objects.item'                    : ['Item', 'Items'],
    'shinken.objects.macromodulation'         : ['MacroModulation', 'MacroModulations'],
    'shinken.objects.pack'                    : ['Pack', 'Packs'],
    'shinken.objects.notificationway'         : ['NotificationWay', 'NotificationWays'],
    'shinken.objects.module'                  : ['Module', 'Modules'],
    'shinken.objects.pollerlink'              : ['PollerLink', 'PollerLinks'],
    'shinken.objects.reactionnerlink'         : ['ReactionnerLink', 'ReactionnerLinks'],
    'shinken.objects.realm'                   : ['Realm', 'Realms'],
    'shinken.objects.receiverlink'            : ['ReceiverLink', 'ReceiverLinks'],
    'shinken.objects.resultmodulation'        : ['Resultmodulation', 'Resultmodulations'],
    'shinken.objects.satellitelink'           : ['SatelliteLink', 'SatelliteLinks'],
    'shinken.objects.schedulingitem'          : ['SchedulingItem'],
    'shinken.objects.schedulerlink'           : ['SchedulerLink', 'SchedulerLinks'],
    'shinken.objects.service'                 : ['Service', 'Services'],
    'shinken.objects.servicedependency'       : ['Servicedependency', 'Servicedependencies'],
    'shinken.objects.serviceescalation'       : ['Serviceescalation', 'Serviceescalations'],
    'shinken.objects.serviceextinfo'          : ['ServiceExtInfo', 'ServicesExtInfo'],
    'shinken.objects.servicegroup'            : ['Servicegroup', 'Servicegroups'],
    'shinken.objects.timeperiod'              : ['Timeperiod', 'Timeperiods'],
    'shinken.objects.trigger'                 : ['Trigger', 'Triggers'],

}


# Classes carrying executable code or administrative power (their code_src /
# command_line is executed or evaluated when the object is used). They are
# excluded from the reduced set used by default on HTTP endpoints: only
# authenticated put_conf endpoints, which legitimately receive full
# configurations, may deserialize them (PICKLE_SAFE conditioned on authn).
# Module objects are included (audit G10): a forged Module conf is passed
# to real module constructors (get_instance) whose attributes drive file
# paths and sockets (database_file, socket, host...), so they must not be
# deserializable on every PUT endpoint -- only on authenticated put_conf,
# the single legitimate flow carrying them (dispatcher conf_package).
CODE_BEARING_CLASSES = frozenset([
    ('shinken.objects.trigger', 'Trigger'),
    ('shinken.objects.trigger', 'Triggers'),
    ('shinken.objects.command', 'DummyCommand'),
    ('shinken.objects.command', 'Command'),
    ('shinken.objects.command', 'Commands'),
    ('shinken.objects.module', 'Module'),
    ('shinken.objects.module', 'Modules'),
])

# Reduced whitelist: PICKLE_SAFE minus the code-bearing classes, as a
# frozenset of (module, class) tuples usable as allowed_classes.
PICKLE_SAFE_REDUCED = frozenset(
    (module, name)
    for module, names in PICKLE_SAFE.items()
    for name in names
    if (module, name) not in CODE_BEARING_CLASSES
)


def make_find_class(allowed_classes=None, audit=None, audit_only=False):
    """Build a find_class function for SafeUnpickler.

    :param allowed_classes: optional set of (module, class) tuples
    restricting the deserializable classes. None keeps the full
    PICKLE_SAFE whitelist (historical behavior).
    :param audit: optional set collecting every (module, class) requested
    during deserialization (G2 step 3 audit mode: inventory the classes
    a flow really carries without blocking anything).
    :param audit_only: when True, a class outside allowed_classes is
    logged (WARNING) and ALLOWED instead of raising -- escape hatch to
    detect unexpected classes without breaking a flow. The global
    PICKLE_SAFE whitelist is NEVER relaxed by this mode.
    """
    def find_class(module, name):
        if audit is not None:
            audit.add((module, name))
        if module not in PICKLE_SAFE:
            raise ValueError('Attempting to unpickle unsafe module %s' % module)
        if name not in PICKLE_SAFE[module]:
            raise ValueError('Attempting to unpickle unsafe class %s/%s' %
                             (module, name))
        if allowed_classes is not None and (module, name) not in allowed_classes:
            if audit_only:
                # Lazy import: shinken.log imports shinken.brok which
                # imports shinken.serializer which imports this module
                # (circular at module load time).
                from shinken.log import logger
                logger.warning(
                    'Deserialize audit-only: unexpected class %s/%s '
                    'allowed (flow restriction in audit-only mode)', module, name)
            else:
                raise ValueError('Attempting to unpickle non-allowed class %s/%s' %
                                 (module, name))
        __import__(module)
        mod = sys.modules[module]
        return getattr(mod, name)
    return find_class


import pickle


class SafeUnpickler(pickle.Unpickler):

    def __init__(self, *args, **kwargs):
        self._allowed_classes = kwargs.pop('allowed_classes', None)
        self._audit = kwargs.pop('audit', None)
        self._audit_only = kwargs.pop('audit_only', False)
        pickle.Unpickler.__init__(self, *args, **kwargs)
        # Instance attribute shadows the class-level method: each unpickler
        # can be restricted to a subset of the whitelist.
        self.find_class = make_find_class(self._allowed_classes,
                                          audit=self._audit,
                                          audit_only=self._audit_only)
