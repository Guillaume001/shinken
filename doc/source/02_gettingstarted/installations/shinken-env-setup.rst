.. _gettingstarted/installations/shinken-env-setup:

================================
Configure Shinken for Production
================================

If you have installed Shinken with packages, they should be production-ready. Otherwise, you should do the following steps to ensure everything is fine.


Enable Shinken at boot
=======================

This depend on your Linux distribution (actually it's related to the init mechanism : upstart, systemd, sysv ..) you may use one of the following tool.

Systemd
--------

This enable Shinken service on a systemd base OS. Note that a Shinken service can be used to start all service.

::

  for i in arbiter poller reactionner scheduler broker receiver; do
  systemctl enable shinken-$i.service;
  done


Enable Shinken at boot
----------------------

Shinken runs as systemd services on the supported targets (AlmaLinux
8/9/10, Debian 11/12/13). Each daemon has its own unit; enable and
start them with::

  systemctl enable --now shinken-arbiter shinken-scheduler \
      shinken-poller shinken-broker shinken-reactionner shinken-receiver

Start Shinken
==============

Once enabled, the daemons are managed with systemd::

  systemctl start shinken-arbiter    # or restart / stop / status


Configure Shinken for Sandbox
==============================

To try Shinken from a source checkout, the simplest entry point is the
test suite (``test/run_tests.sh``), which exercises the daemons against
the configurations in ``test/etc/``. For a real run, install the
packages (see ``packaging/README.rst``) and start the daemons with
systemd, or render the configuration templates with
``python setup.py post_install`` before launching the daemons by hand.


Configure Shinken for Development
==================================

If you are willing to edit Shinken source code, you should have chosen the third installation method.
In this case you have currently the whole source code in a directory.

The first thing to do is edit the **etc/shinken.cfg** and change the shinken user and group (you can comment the line). You don't need a shinken user do you?
Just run shinken as the current user, creating user is for real shinken setup :)

To manually launch Shinken do the following :

::

   ./bin/shinken-scheduler -c /etc/shinken/daemons/schedulerd.ini -d
   ./bin/shinken-poller -c /etc/shinken/daemons/pollerd.ini -d
   ./bin/shinken-broker -c /etc/shinken/daemons/brokerd.ini -d
   ./bin/shinken-reactionner -c /etc/shinken/daemons/reactionnerd.ini -d
   ./bin/shinken-arbiter -c /etc/shinken/shinken.cfg -d
   ./bin/shinken-receiver -c /etc/shinken/daemons/receiverd.ini -d

