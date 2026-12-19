Shinken packaging
=================

This directory (plus the top-level ``debian/`` directory, required by
the Debian tooling) builds self-contained Shinken packages for the
supported targets: AlmaLinux 8/9/10 (RPM) and Debian 12/13 (deb).

Design
------

The project requires Python >= 3.12. No single Python version is
available in the repositories of all supported targets (AlmaLinux has
3.12 in AppStream on 8.10/9 and as platform Python on 10, but Debian
12 ships 3.11), so the packages do **not** depend on the
distribution Python. Each package bundles:

* a complete CPython 3.12 runtime (python-build-standalone, fetched via
  ``uv python install``), installed at ``/usr/lib/shinken/python``;
* Shinken itself (wheel built from this tree) and its Python
  dependencies, installed into that runtime **from uv.lock**
  (``uv export --locked`` + ``uv pip sync``): versions are pinned and
  every hash is verified at build time;
* the configuration in ``/etc/shinken`` (templates rendered for the
  packaged paths), the modules in ``/usr/lib/shinken/modules`` and the
  plugins in ``/usr/lib/shinken/libexec``;
* systemd units (``packaging/systemd/``), a tmpfiles.d snippet creating
  ``/run/shinken``, a logrotate configuration, and the daemon man pages
  (``packaging/man/``, salvaged from the old ``for_fedora/`` directory
  and modernized).

``/usr/bin/shinken-*`` are symlinks into the bundled runtime. The
daemons run as the ``nagios`` system user (reused when already
present, e.g. Nagios migrations; created by the package maintainer
scripts otherwise).

Both package families share the same staged content:
``packaging/stage.sh`` does the whole staging into a build root, without
requiring root (absolute references such as script shebangs are
rewritten from the build root to the final prefix).

Package split
-------------

Both families ship seven packages, following the historic Shinken
layout: a server only installs the daemon roles it must run.

* ``shinken``: the common package — bundled runtime, shinken library,
  modules, plugins, shared configuration, tmpfiles.d, logrotate, and
  the ``nagios`` account creation;
* ``shinken-arbiter``, ``shinken-broker``, ``shinken-poller``,
  ``shinken-scheduler``, ``shinken-receiver``, ``shinken-reactionner``:
  one daemon each — its systemd unit, its configuration
  (``/etc/shinken/<daemon>s/`` and ``/etc/shinken/daemons/<daemon>d.ini``
  when applicable), its ``/usr/bin/shinken-<daemon>`` symlink and its
  man page. Each depends on the exact version of the common package,
  and its systemd scriptlets only manage its own unit.

The rpm spec declares the subpackages with an explicit, non-overlapping
``%files`` split; the deb recipe stages into ``debian/tmp`` and
``dh_install`` dispatches the tree via the ``debian/*.install`` files
(``dh_missing --fail-missing`` fails the build on any undispatched
file). The CI globs (``packages/*.rpm``, ``packages/*.deb``) build,
install and sign all of them without per-package logic.

Layout
------

===============================  ======================================
Path                             Content
===============================  ======================================
``packaging/stage.sh``           shared staging script (see its header)
``packaging/systemd/``           systemd units for the 6 daemons
``packaging/tmpfiles.d/``        /run/shinken creation
``packaging/logrotate.d/``       log rotation for /var/log/shinken
``packaging/man/``               daemon man pages (installed gzipped in
                                 /usr/share/man/man8)
``packaging/rpm/shinken.spec``   RPM recipe (AlmaLinux 8/9/10)
``debian/``                      Debian recipe (Debian 12/13)
===============================  ======================================

Building a .deb
---------------

Requires ``debhelper`` (``apt install debhelper``) and ``uv`` on PATH::

    dpkg-buildpackage -us -uc -b

The package lands in the parent directory. The build needs no root
(``Rules-Requires-Root: no``).

Building an .rpm
----------------

Requires ``rpmbuild`` and ``uv`` on PATH::

    mkdir -p ~/rpmbuild/SOURCES
    packaging/make-source-tarball.sh ~/rpmbuild/SOURCES
    rpmbuild -bb --define "_topdir $HOME/rpmbuild" packaging/rpm/shinken.spec

``make-source-tarball.sh`` builds the source tarball from the working
tree (no git required, so it also works in minimal CI containers); its
name and top-level directory match ``Name-Version`` from the spec
(``~`` is the rpm/deb "pre-release" marker: ``3.0.0~rc1`` sorts before
``3.0.0``).

Releasing a new version
-----------------------

Bump all three, the staging script fails the build on mismatch:

1. ``VERSION`` in ``shinken/bin/__init__.py`` (e.g. ``3.0.0rc2``);
2. ``Version:`` in ``packaging/rpm/shinken.spec`` (``3.0.0~rc2``);
3. the top entry of ``debian/changelog`` (``3.0.0~rc2-1``).

GitHub Actions builds the packages on every supported target (see
``.github/workflows/ci.yml``).
