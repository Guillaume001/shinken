# Shinken RPM packages.
#
# The packages use the target's SYSTEM Python: EL8.10/9 provide
# python3.12 in AppStream, EL10 provides python3 (3.12) in BaseOS.
# Only the Python dependencies are embedded, in a lightweight
# virtualenv built on that interpreter (packaging/stage.sh); the
# interpreter, standard library and OpenSSL come from the system.
# Python dependencies are pinned in uv.lock (hash-verified at build
# time).
#
# The package set is split by daemon, like the historic Shinken
# packaging: shinken holds the common files (runtime, libraries,
# shared configuration) and each shinken-<daemon> subpackage carries
# one daemon's systemd unit, configuration and command symlink, and
# requires the common package. Install only the daemons a given
# server must run.
#
# Build from a source checkout (root not required):
#   mkdir -p ~/rpmbuild/SOURCES
#   packaging/make-source-tarball.sh ~/rpmbuild/SOURCES
#   rpmbuild -bb --define "_topdir $HOME/rpmbuild" packaging/rpm/shinken.spec
#
# Requires: uv on PATH (https://docs.astral.sh/uv/).
# Keep Version: in sync with shinken/bin/__init__.py VERSION (the
# staging script fails the build on mismatch).

# Nothing here is compiled from source: the bundled runtime and the
# Python wheels are prebuilt, so there is no debuginfo to produce.
%global debug_package %{nil}

# Do not run the brp post-processing scripts (__os_install_post chains
# brp-strip, brp-python-bytecompile, ... depending on the distro).
# stripping CORRUPTS python-build-standalone ELF objects (observed:
# ".dynstr section not in segment", then "no version information
# available" at runtime), and bytecompilation would add .pyc files the
# deb package does not have. The package contains no self-compiled
# binary, so there is nothing legitimate left to post-process.
%global __os_install_post %{nil}

# Do not rely on distro-overridden directory macros (_sysconfdir,
# _sharedstatedir, _localstatedir have different defaults depending on
# the distro/rpm config): use explicit FHS paths below. _unitdir comes
# from the systemd macros but gets a fallback for minimal build roots.
%{!?_unitdir:%global _unitdir /usr/lib/systemd/system}

# System Python of the target: AppStream python3.12 on EL8/9,
# BaseOS python3 (3.12) on EL10.
%if 0%{?el8} || 0%{?el9}
%global python_pkg python3.12
%global python_bin /usr/bin/python3.12
%else
%global python_pkg python3
%global python_bin /usr/bin/python3
%endif

# The bundled CPython runtime and the shipped plugins live in a private
# prefix: their ELF objects and scripts must neither provide system
# sonames nor generate automatic requires (the runtime bundles its own
# OpenSSL/zlib/...; the system deps are declared explicitly below).
%global __provides_exclude_from ^%{_prefix}/lib/shinken/.*$
%global __requires_exclude_from ^%{_prefix}/lib/shinken/.*$

Name:           shinken
Version:        3.0.0~rc1
Release:        1%{?dist}
Summary:        Flexible monitoring framework (Nagios-compatible), common files

License:        AGPL-3.0-or-later
URL:            https://www.shinken-monitoring.org
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  systemd
BuildRequires:  %{python_pkg}
# System requirements measured on the staged venv ELF objects (ldd):
# glibc >= 2.28 (EL8 has exactly 2.28) and zlib. pycurl's manylinux
# wheel vendors its own OpenSSL/libcurl/... (pycurl.libs), so no
# system libcurl/openssl is needed. Automatic requires from the
# private prefix are excluded above, hence this explicit list.
Requires:       %{python_pkg}
Requires:       glibc >= 2.28
Requires:       zlib
Requires:       systemd
Requires:       logrotate
Requires:       openssl
Requires(pre):  shadow-utils

%description
Shinken is a monitoring framework compatible with Nagios configuration
and plugins. This package provides the common files: the shinken
library, a lightweight virtualenv built on the system Python with the
dependencies pinned in uv.lock, the modules and plugins, and the
shared configuration. The interpreter and OpenSSL come from the
system.

Install the shinken-<daemon> subpackages for the daemons a server
must run (arbiter, broker, poller, scheduler, receiver, reactionner);
each of them requires this package.

%prep
%setup -q -n %{name}-%{version}

%build
# Nothing to compile: packaging/stage.sh builds the Python wheel and
# stages the complete installation into the build root.

%install
rm -rf %{buildroot}
packaging/stage.sh --buildroot %{buildroot} \
    --unitdir %{_unitdir} \
    --python %{python_bin} \
    --nagios-plugins-dir %{_libdir}/nagios/plugins \
    --expect-version %{version}

%pre
# Reuse the existing nagios account when present (Nagios migrations),
# create it otherwise.
getent group nagios >/dev/null || groupadd -r nagios
getent passwd nagios >/dev/null || \
    useradd -r -g nagios -d /var/lib/shinken -s /sbin/nologin \
    -c "Shinken monitoring daemon" nagios
exit 0

%post
chown nagios:nagios /var/lib/shinken /var/log/shinken
systemd-tmpfiles --create /usr/lib/tmpfiles.d/shinken.conf || :
# Generate SSL certificates if missing (never overwrites existing ones).
# No certificate or key ships in the package.
[ -x /usr/lib/shinken/gen-certs.sh ] && /usr/lib/shinken/gen-certs.sh || :
# Generate the inter-daemon shared secret if missing (never overwrites an
# existing one). Not listed in %%files on purpose: the secret is created
# post-install and must survive package removal/upgrades.
[ -x /usr/lib/shinken/gen-shared-secret.sh ] && /usr/lib/shinken/gen-shared-secret.sh || :

%files
%license COPYING
%{_prefix}/bin/shinken
%{_prefix}/bin/shinken-discovery
%{_prefix}/lib/shinken/
%{_prefix}/lib/tmpfiles.d/shinken.conf
%config(noreplace) /etc/logrotate.d/shinken
%dir /etc/shinken
%config(noreplace) /etc/shinken/shinken.cfg
%config(noreplace) /etc/shinken/dev.cfg
%config(noreplace) /etc/shinken/sample.cfg
%config(noreplace) /etc/shinken/certs/
%config(noreplace) /etc/shinken/commands/
%config(noreplace) /etc/shinken/contactgroups/
%config(noreplace) /etc/shinken/contacts/
%config(noreplace) /etc/shinken/dependencies/
%config(noreplace) /etc/shinken/discovery/
%config(noreplace) /etc/shinken/escalations/
%config(noreplace) /etc/shinken/hostgroups/
%config(noreplace) /etc/shinken/hosts/
%config(noreplace) /etc/shinken/modules/
%config(noreplace) /etc/shinken/notificationways/
%config(noreplace) /etc/shinken/packs/
%config(noreplace) /etc/shinken/realms/
%config(noreplace) /etc/shinken/resource.d/
%config(noreplace) /etc/shinken/sample/
%config(noreplace) /etc/shinken/servicegroups/
%config(noreplace) /etc/shinken/services/
%config(noreplace) /etc/shinken/templates/
%config(noreplace) /etc/shinken/timeperiods/
%dir /etc/shinken/daemons
/usr/share/man/man8/shinken-discovery.8.gz
%dir /var/lib/shinken
%dir /var/lib/shinken/modules
/var/lib/shinken/modules/README
%dir /var/log/shinken

# ---------------------------------------------------------------------------
# Daemon subpackages. Each one carries a single daemon's systemd unit,
# configuration, command symlink and man page, and requires the common
# shinken package. The systemd scriptlets are per-subpackage so that
# installing/removing one daemon only manages its own unit.
# ---------------------------------------------------------------------------

%package arbiter
Summary:        Shinken arbiter daemon (configuration dispatch, high availability)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
%{?systemd_requires}

%description arbiter
The Shinken arbiter reads the configuration, splits it into parts and
dispatches them to the schedulers; it also handles high availability.

%post arbiter
%systemd_post shinken-arbiter.service

%preun arbiter
%systemd_preun shinken-arbiter.service

%postun arbiter
%systemd_postun shinken-arbiter.service

%files arbiter
%{_unitdir}/shinken-arbiter.service
%{_prefix}/bin/shinken-arbiter
%config(noreplace) /etc/shinken/arbiters/
/usr/share/man/man8/shinken-arbiter.8.gz

%package broker
Summary:        Shinken broker daemon (monitoring data and modules)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
%{?systemd_requires}

%description broker
The Shinken broker gets the monitoring data from the schedulers and
manages the output modules (logs, status databases, frontends...).

%post broker
%systemd_post shinken-broker.service

%preun broker
%systemd_preun shinken-broker.service

%postun broker
%systemd_postun shinken-broker.service

%files broker
%{_unitdir}/shinken-broker.service
%{_prefix}/bin/shinken-broker
%config(noreplace) /etc/shinken/brokers/
%config(noreplace) /etc/shinken/daemons/brokerd.ini
/usr/share/man/man8/shinken-broker.8.gz

%package poller
Summary:        Shinken poller daemon (executes the check plugins)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
# The poller executes the check plugins: pull the nagios plugins in.
# nagios-plugins-all is a metapackage from EPEL pulling every check
# plugin (each check is its own sub-package on EL). Installing it
# requires the EPEL *and* CRB repos enabled (some plugin deps come
# from CRB).
Requires:       nagios-plugins-all
%{?systemd_requires}

%description poller
The Shinken poller executes the monitoring plugins (the checks)
ordered by the schedulers and returns the results.

%post poller
%systemd_post shinken-poller.service

%preun poller
%systemd_preun shinken-poller.service

%postun poller
%systemd_postun shinken-poller.service

%files poller
%{_unitdir}/shinken-poller.service
%{_prefix}/bin/shinken-poller
%config(noreplace) /etc/shinken/pollers/
%config(noreplace) /etc/shinken/daemons/pollerd.ini
/usr/share/man/man8/shinken-poller.8.gz

%package scheduler
Summary:        Shinken scheduler daemon (orchestrates checks and notifications)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
%{?systemd_requires}

%description scheduler
The Shinken scheduler orchestrates the checks and the notifications
for the hosts and services it is responsible for.

%post scheduler
%systemd_post shinken-scheduler.service

%preun scheduler
%systemd_preun shinken-scheduler.service

%postun scheduler
%systemd_postun shinken-scheduler.service

%files scheduler
%{_unitdir}/shinken-scheduler.service
%{_prefix}/bin/shinken-scheduler
%config(noreplace) /etc/shinken/schedulers/
%config(noreplace) /etc/shinken/daemons/schedulerd.ini
/usr/share/man/man8/shinken-scheduler.8.gz

%package receiver
Summary:        Shinken receiver daemon (passive check results)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
%{?systemd_requires}

%description receiver
The Shinken receiver collects passive check results (NSCA and similar
feeds) and forwards them to the arbiters.

%post receiver
%systemd_post shinken-receiver.service

%preun receiver
%systemd_preun shinken-receiver.service

%postun receiver
%systemd_postun shinken-receiver.service

%files receiver
%{_unitdir}/shinken-receiver.service
%{_prefix}/bin/shinken-receiver
%config(noreplace) /etc/shinken/receivers/
%config(noreplace) /etc/shinken/daemons/receiverd.ini
/usr/share/man/man8/shinken-receiver.8.gz

%package reactionner
Summary:        Shinken reactionner daemon (notifications and event handlers)
Requires:       %{name} = %{version}-%{release}
Requires:       systemd
%{?systemd_requires}

%description reactionner
The Shinken reactionner executes the notification commands and the
event handlers ordered by the schedulers.

%post reactionner
%systemd_post shinken-reactionner.service

%preun reactionner
%systemd_preun shinken-reactionner.service

%postun reactionner
%systemd_postun shinken-reactionner.service

%files reactionner
%{_unitdir}/shinken-reactionner.service
%{_prefix}/bin/shinken-reactionner
%config(noreplace) /etc/shinken/reactionners/
%config(noreplace) /etc/shinken/daemons/reactionnerd.ini
/usr/share/man/man8/shinken-reactionner.8.gz

%changelog
* Sat Dec 19 2026 Shinken Developers <shinken-devel@lists.sourceforge.net> - 3.0.0~rc1-1
- Self-contained CPython 3.12 runtime, dependencies pinned and
  hash-verified from uv.lock, tmpfiles.d and logrotate configuration.
- Split by daemon: shinken holds the common files (bundled runtime,
  library, shared configuration) and each shinken-<daemon> subpackage
  carries one daemon's systemd unit, configuration, command symlink
  and man page, requiring the common package. Systemd scriptlets are
  per-subpackage.
