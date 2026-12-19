.. _development/test-driven-development:

=======================
Test Driven Development
=======================


Introduction
============

Test Driven Development
-----------------------

In a strict sense TDD is:

  * Create the test case for your new function (valid and invalid input, limits, expected output)
  * Run the test, make sure it fails as planned.
  * Code your function, run the test against it and eventually have it succeed.
  * Once the function works, re-factor the code for efficiency, readability, comments, logging and anything else required.
  * Any scope changes should be handled by new functions, by adding new test cases or by modifying the existing test case (dangerous for existing code).
  * See the ` Wikipedia article about TDD`_ for more information.

There are different test levels :

  * Commit level tests : These should be as quick as possible, so everyone can launch them in a few seconds.
  * Integration tests : Integration tests should be more extensive and can have longer execution periods as these are launched less often (before a release, or in a integration server).


TDD in Shinken
--------------

We think all functions and features should have a test case. Shinken has a system to run automated tests that pinpoint any issues. This is used prior to commit, at regular intervals and when preparing a release.

Shinken uses Test Driven Development to achieve agility and stability in its software development process. Developers must adhere to the described methods in order to maintain a high quality standard.

We know some functions will be hard to test (databases for example), so let's do our best, we can't have 100% coverage. Tests should cover the various input and expected output of a function. Tests can also cover end-to-end cases for performance, stability and features. Test can also be classified in their time to run, quick tests for commit level validation and integration tests that go in-depth.

We are not saying "all patches should be sent with tests", but new features/functions should have tests. First, the submitter knows what his code is designed to do, second this will save us from having to create one or more test cases later on when something gets broken. Test examples can be found in the ``test/`` directory of the repository.


Add test to Shinken
===================

I guess you have come here to chew bubblegum and create tests ... and you are all out of bubblegum! Lucky you are, here is some help to create tests!


Create a test
-------------

Tests use the standard python ``unittest`` module. All you have to know is that something (a class or a method) containing the "test" string will be run. The typical way to create a new test is to copy paste from a simple one. We suggest ``test/test_bad_contact_call.py`` for example which is very small.

Here is the file :

::

  from shinken_test import *

  class TestConfig(ShinkenTest):

      def setUp(self):
          self.setup_with_file('etc/nagios_bad_contact_call.cfg')

      def test_bad_contact_call(self):
          # The service got an unknown contact. It should raise an error
          svc = self.conf.services.find_srv_by_name_and_hostname("test_host_0", "test_ok_0")
          print("Contacts:", svc.contacts)
          self.assertFalse(svc.is_correct())

  if __name__ == '__main__':
      unittest.main()


Basically what unittest does is run every method containing "test" in all classes containing "test". Here there is only one test : test_bad_contact_call.
The setUp function is a special one : it is called before every test method to set up the test. You can also execute a special function after each test by defining a tearDown() method.

So the only thing you have to do is rename the function and write whatever you want to test inside!

This is more or less the only thing you have to do if you want to write a test from scratch. See https://docs.python.org/3/library/unittest.html for more detail about unittest.

If you are testing more complex stuff you may use other tests as template. For example broker module tests are a lot different and need some scheduling statements to simulate real behavior.


Executing tests
---------------

Tests require **Python 3.12 or newer** and the locked dependencies::

  uv sync --group dev

Run the whole suite (each ``test/test_*.py`` file runs in its own
process, so tests cannot leak state into each other)::

  test/run_tests.sh

Or only specific files::

  test/run_tests.sh test/test_hosts.py test/test_config.py

A single test file can also be run directly::

  cd test && python test_hosts.py

The runner accepts two environment variables:

* ``PYTHON``: the interpreter to use (default: ``.venv/bin/python``
  when present, else ``python3``)
* ``TIMEOUT``: per-test timeout in seconds (default: 300)

The runner kills daemons left behind by a test (via their pid files)
before running the next one, and exits non-zero if any test fails.


Continuous integration
----------------------

GitHub Actions (``.github/workflows/ci.yml``) runs on every push and
pull request:

* the unit test suite on **Python 3.12, 3.13 and 3.14** (``test:py312``,
  ``test:py313`` and ``test:py314`` jobs), with dependencies installed
  from ``uv.lock``
  (``uv sync --locked``: pinned versions, verified hashes);
* the **deb packages on Debian 11/12/13** and the **rpm packages on
  AlmaLinux 8/9/10**, each followed by an install smoke test on the
  target distribution (package installation + arbiter configuration
  pre-flight check).

See ``packaging/README.rst`` for the package build details.

.. _ Wikipedia article about TDD: http://en.wikipedia.org/wiki/Test-driven_development
