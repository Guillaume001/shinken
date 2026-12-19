===================================
Presentation of the Shinken project
===================================

Welcome to the Shinken project.

.. image:: https://api.travis-ci.org/naparuba/shinken.svg?branch=master
  :target: https://travis-ci.org/naparuba/shinken


Shinken is a modern, Nagios compatible monitoring framework, written in
Python. Its main goal is to give users a flexible architecture for
their monitoring system that is designed to scale to large environments.

Shinken is backwards-compatible with the Nagios configuration standard
and plugins. It runs on GNU/Linux; the supported build targets are
AlmaLinux 8/9/10 and Debian 11/12/13.

Requirements
============

Shinken requires **Python 3.13 or newer**. On the supported targets
this Python is installed alongside the system Python, for example with
`uv <https://docs.astral.sh/uv/>`_ or python-build-standalone.

Python dependencies are declared in ``pyproject.toml`` (minimum
versions) and pinned **with their hashes** in ``uv.lock``:

* ``uv sync`` creates the environment from the lock file and verifies
  the hash of every downloaded artifact
* ``uv sync --group dev`` also installs the development/test
  dependencies (PEP 735 dependency group)
* ``uv lock --upgrade`` deliberately refreshes the lock file when
  dependencies change — review the diff before committing it
* ``uv sync --locked`` fails if the lock file is out of sync with
  ``pyproject.toml`` (use it in CI)

Building the package (wheel/sdist) is done with ``uv build``.


Installing Shinken
==================

See the `Documentation`__ 

__ https://shinken.readthedocs.org/en/latest/02_gettingstarted/installations/shinken-installation.html



Update
------

From a source checkout, re-sync the environment (installs the project
in editable mode plus the locked dependencies)::

  uv sync --group dev

It will only update the shinken lib and scripts, but won't touch your current configuration


Running
-------

Shinken is installed with `init.d` scripts, enables them at boot time and starts them right after the install process ends. Based on your linux distro you only need to do:

  chkconfig --add shinken
  chkconfig shinken on

or :

  update-rc.d shinken defaults 20



Where is the configuration?
===========================

The configuration is on the directory, `/etc/shinken`.


Where are the logs?
===================

Logs are in /var/log/shinken
(what did you expect?)


I got a bug, how to launch the daemons in debug mode?
=====================================================

You only need to launch:

  /etc/init.d/shinken -d start

Debug logs will be based on the log directory (/var/log/shinken)


I switched from Nagios, do I need to change my existing Nagios configuration?
=============================================================================

No, there is no need to change the existing configuration - unless
you want to add some new hosts and services. Once you are comfortable
with Shinken you can start to use its unique and powerful features.


Learn more about how to use and configure Shinken
=================================================

Jump to the Shinken documentation__.

__ https://shinken.readthedocs.org/en/latest/


If you find a bug
================================

Bugs are tracked in the `issue list on GitHub`__ . Always search for existing issues before filing a new one (use the search field at the top of the page).
When filing a new bug, please remember to include:

*	A helpful title - use descriptive keywords in the title and body so others can find your bug (avoiding duplicates).
*	Steps to reproduce the problem, with actual vs. expected results
*	Shinken version (or if you're pulling directly from the Git repo, your current commit SHA - use git rev-parse HEAD)
*	OS version
*	If the problem happens with specific code, link to test files (`gist.github.com`__  is a great place to upload code).
*	Screenshots are very helpful if you're seeing an error message or a UI display problem. (Just drag an image into the issue description field to include it).

__ https://github.com/naparuba/shinken/issues/
__ https://gist.github.com/

