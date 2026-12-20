#!/usr/bin/env python3
# Copyright (C) 2009-2014:
#    Gabes Jean, naparuba@gmail.com
#    Gerhard Lausser, Gerhard.Lausser@consol.de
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

#
# This file is used to test reading and processing of config files
#


from shinken_test import *
from shinken.macroresolver import MacroResolver
from shinken.commandcall import CommandCall
from shinken.objects import Command


class TestMacroResolver(ShinkenTest):
    # setUp is inherited from ShinkenTest

    def setUp(self):
        self.setup_with_file('etc/shinken_macroresolver.cfg')


    def get_mr(self):
        mr = MacroResolver()
        mr.init(self.conf)
        return mr

    def get_hst_svc(self):
        svc = self.sched.services.find_srv_by_name_and_hostname("test_host_0", "test_ok_0")
        hst = self.sched.hosts.find_by_name("test_host_0")
        return (svc, hst)

    def test_resolv_simple(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        com = mr.resolve_command(svc.check_command, data)
        print(com)
        self.assertEqual("plugins/test_servicecheck.pl --type=ok --failchance=5% --previous-state=PENDING --state-duration=0 --total-critical-on-host=0 --total-warning-on-host=0 --hostname test_host_0 --servicedesc test_ok_0 --custom custvalue", com)


    # Here call with a special macro TOTALHOSTSUP
    # but call it as arg. So will need 2 pass in macro resolver
    # at last to resolv it.
    def test_special_macros(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        hst.state = 'UP'
        dummy_call = "special_macro!$TOTALHOSTSUP$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing 1', com)



    # Here call with a special macro HOSTREALM
    def test_special_macros_realm(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        hst.state = 'UP'
        dummy_call = "special_macro!$HOSTREALM$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing Default', com)


    # For output macro we want to delete all illegal macro caracter
    def test_illegal_macro_output_chars(self):
        "$HOSTOUTPUT$, $HOSTPERFDATA$, $HOSTACKAUTHOR$, $HOSTACKCOMMENT$, $SERVICEOUTPUT$, $SERVICEPERFDATA$, $SERVICEACKAUTHOR$, and $SERVICEACKCOMMENT$ "
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        illegal_macro_output_chars = self.sched.conf.illegal_macro_output_chars
        print("Illegal macros caracters:", illegal_macro_output_chars)
        hst.output = 'monculcestdupoulet'
        dummy_call = "special_macro!$HOSTOUTPUT$"

        for c in illegal_macro_output_chars:
            hst.output = 'monculcestdupoulet' + c
            cc = CommandCall(self.conf.commands, dummy_call)
            com = mr.resolve_command(cc, data)
            print(com)
            self.assertEqual('plugins/nothing monculcestdupoulet', com)

    # LONGSERVICEOUTPUT/LONGHOSTOUTPUT are plugin output too: they must be
    # stripped from illegal characters like the other output macros
    # (regression: they were missing from output_macros).
    def test_long_output_macros_sanitized(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        illegal_macro_output_chars = self.sched.conf.illegal_macro_output_chars
        for c in illegal_macro_output_chars:
            svc.long_output = 'line1' + c + 'line2'
            cc = CommandCall(self.conf.commands, "special_macro!$LONGSERVICEOUTPUT$")
            com = mr.resolve_command(cc, data)
            self.assertEqual('plugins/nothing line1line2', com)
            hst.long_output = 'line1' + c + 'line2'
            cc = CommandCall(self.conf.commands, "special_macro!$LONGHOSTOUTPUT$")
            com = mr.resolve_command(cc, data)
            self.assertEqual('plugins/nothing line1line2', com)

    # Custom vars can be changed at runtime by external commands
    # (CHANGE_CUSTOM_SVC_VAR & friends), so they are potentially
    # attacker-controlled and must be stripped like output macros
    # (regression: the CUSTOM branch had no sanitization at all).
    def test_custom_macro_sanitized(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        illegal_macro_output_chars = self.sched.conf.illegal_macro_output_chars
        for c in illegal_macro_output_chars:
            svc.customs['_CUSTNAME'] = 'value' + c + 'x'
            cc = CommandCall(self.conf.commands, "special_macro!$_SERVICECUSTNAME$")
            com = mr.resolve_command(cc, data)
            self.assertEqual('plugins/nothing valuex', com)

    # Reprise du PoC de l'audit de securite: un output forge (breakout de
    # quote + ';', backticks, $(), pipe, chainage, newline) ne doit plus
    # pouvoir injecter du shell dans la ligne de commande resolue. On
    # utilise la liste du nouveau defaut (avec ';' et '\n').
    def test_forged_output_shell_injection_blocked(self):
        self.conf.illegal_macro_output_chars = '`~\\$&|\'"<>;\n'
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()

        forged_outputs = [
            "x'; touch /tmp/shinken-pwn-macro; #'",  # breakout de quote + ;
            'x`touch /tmp/shinken-pwn-macro`',        # backticks
            'x$(touch /tmp/shinken-pwn-macro)',       # substitution $()
            'x|touch /tmp/shinken-pwn-macro',         # pipe
            'x&&touch /tmp/shinken-pwn-macro',        # chainage
            'x> /tmp/shinken-pwn-macro',              # redirection
            'x\ntouch /tmp/shinken-pwn-macro',        # newline
        ]
        # Aucun de ces caracteres ne doit survivre a la substitution:
        # sans separateur de commande ni substitution, le texte injecte
        # devient des arguments inertes du plugin.
        dangerous = (';', '`', '$', '|', '&', '<', '>', '\n', "'", '"', '\\')
        for output in forged_outputs:
            svc.output = output
            svc.long_output = output
            hst.output = output
            hst.long_output = output
            for macro in ('$SERVICEOUTPUT$', '$LONGSERVICEOUTPUT$',
                          '$HOSTOUTPUT$', '$LONGHOSTOUTPUT$'):
                cc = CommandCall(self.conf.commands, "special_macro!" + macro)
                com = mr.resolve_command(cc, data)
                for d in dangerous:
                    self.assertNotIn(d, com,
                                     'caractere %r surviving in %r (output %r, macro %s)'
                                     % (d, com, output, macro))

    # Le defaut de illegal_macro_output_chars doit etre non vide et
    # couvrir les vecteurs d'injection shell confirmes par l'audit.
    def test_default_illegal_macro_output_chars_is_shell_safe(self):
        from shinken.objects.config import Config
        default = Config.properties['illegal_macro_output_chars'].default
        self.assertNotEqual('', default)
        for c in (';', '`', '$', '|', '&', '<', '>', '\n', "'", '"'):
            self.assertIn(c, default)

    def test_env_macros(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        data.append(self.conf)

        env = mr.get_env_macros(data)
        print("Env:", env        )
        self.assertNotEqual(env, {})
        self.assertEqual('test_host_0', env['NAGIOS_HOSTNAME'])
        self.assertEqual('0.0', env['NAGIOS_SERVICEPERCENTCHANGE'])
        self.assertEqual('custvalue', env['NAGIOS__SERVICECUSTNAME'])
        self.assertEqual('gnulinux', env['NAGIOS__HOSTOSTYPE'])
        self.assertNotIn('NAGIOS_USER1', env)


    def test_resource_file(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = svc.get_data_for_checks()
        dummy_call = "special_macro!$USER1$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        self.assertEqual('plugins/nothing plugins', com)

        dummy_call = "special_macro!$INTERESTINGVARIABLE$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print("CUCU", com)
        self.assertEqual('plugins/nothing interestingvalue', com)

        # Look for multiple = in lines, should split the first
        # and keep others in the macro value
        dummy_call = "special_macro!$ANOTHERVALUE$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print("CUCU", com)
        self.assertEqual('plugins/nothing blabla=toto', com)



    # Look at on demand macros
    def test_ondemand_macros(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = hst.get_data_for_checks()
        hst.state = 'UP'
        svc.state = 'UNKNOWN'

        # Ok sample host call
        dummy_call = "special_macro!$HOSTSTATE:test_host_0$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing UP', com)

        # Call with a void host name, means : myhost
        data = hst.get_data_for_checks()
        dummy_call = "special_macro!$HOSTSTATE:$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing UP', com)

        # Now with a service, for our implicit host state
        data = svc.get_data_for_checks()
        dummy_call = "special_macro!$HOSTSTATE:test_host_0$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing UP', com)


        # Now with a service, for our implicit host state
        data = svc.get_data_for_checks()
        dummy_call = "special_macro!$HOSTSTATE:$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing UP', com)

        # Now prepare another service
        svc2 = self.sched.services.find_srv_by_name_and_hostname("test_host_0", "test_another_service")
        svc2.output = 'you should not pass'

        # Now call this data from our previous service
        data = svc.get_data_for_checks()
        dummy_call = "special_macro!$SERVICEOUTPUT:test_host_0:test_another_service$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing you should not pass', com)

        # Ok now with a host implicit way
        data = svc.get_data_for_checks()
        dummy_call = "special_macro!$SERVICEOUTPUT::test_another_service$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing you should not pass', com)



    # Look at on demand macros
    def test_hostadressX_macros(self):
        mr = self.get_mr()
        (svc, hst) = self.get_hst_svc()
        data = hst.get_data_for_checks()

        # Ok sample host call
        dummy_call = "special_macro!$HOSTADDRESS6$"
        cc = CommandCall(self.conf.commands, dummy_call)
        com = mr.resolve_command(cc, data)
        print(com)
        self.assertEqual('plugins/nothing ::1', com)



if __name__ == '__main__':
    unittest.main()
