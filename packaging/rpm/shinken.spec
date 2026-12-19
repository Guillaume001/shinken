# Shinken RPM package.
#
# Self-contained package: it bundles a CPython 3.12 runtime
# (python-build-standalone, fetched via uv) and the Python dependencies
# pinned in uv.lock (hash-verified at build time). It therefore does
# NOT depend on the distribution Python: although EL 8.10/9/10 provide
# Python 3.12 (AppStream / platform Python), Debian 11/12 do not, and
# one spec builds for all targets.
#
# Build from a git checkout (root not required):
#   mkdir -p ~/rpmbuild/SOURCES
#   git archive --format=tar.gz --prefix=shinken-3.0.0~rc1/ \
#       -o ~/rpmbuild/SOURCES/shinken-3.0.0~rc1.tar.gz HEAD
#   rpmbuild -bb packaging/rpm/shinken.spec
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

# The bundled CPython runtime and the shipped plugins live in a private
# prefix: their ELF objects and scripts must neither provide system
# sonames nor generate automatic requires (the runtime bundles its own
# OpenSSL/zlib/...; the system deps are declared explicitly below).
%global __provides_exclude_from ^%{_prefix}/lib/shinken/.*$
%global __requires_exclude_from ^%{_prefix}/lib/shinken/.*$

Name:           shinken
Version:        3.0.0~rc1
Release:        1%{?dist}
Summary:        Flexible monitoring framework (Nagios-compatible)

License:        AGPL-3.0-or-later
URL:            https://www.shinken-monitoring.org
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  systemd
# System requirements measured on the bundled prebuilt runtime (ELF
# NEEDED entries + symbol versions): glibc >= 2.28 (EL8 has exactly
# 2.28), libgcc (pydantic_core) and zlib. The runtime vendors its own
# OpenSSL/libcurl/... (pycurl.libs), so no system libcurl/openssl is
# needed. Automatic requires from the private prefix are excluded
# above, hence this explicit list.
Requires:       glibc >= 2.28
Requires:       libgcc
Requires:       zlib
Requires:       systemd
Requires:       logrotate
Requires(pre):  shadow-utils
%{?systemd_requires}

%description
Shinken is a monitoring framework compatible with Nagios configuration
and plugins. This package provides the arbiter, scheduler, poller,
broker, reactionner and receiver daemons.

The package is self-contained: it bundles a CPython 3.12 runtime and
the Python dependencies pinned in uv.lock, so it runs on any supported
target regardless of the system Python version.

%prep
%setup -q -n %{name}-%{version}

%build
# Nothing to compile: packaging/stage.sh builds the Python wheel and
# stages the complete installation into the build root.

%install
rm -rf %{buildroot}
packaging/stage.sh --buildroot %{buildroot} \
    --unitdir %{_unitdir} \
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
%systemd_post shinken-arbiter.service shinken-broker.service shinken-scheduler.service shinken-poller.service shinken-reactionner.service shinken-receiver.service

%preun
%systemd_preun shinken-arbiter.service shinken-broker.service shinken-scheduler.service shinken-poller.service shinken-reactionner.service shinken-receiver.service

%postun
%systemd_postun shinken-arbiter.service shinken-broker.service shinken-scheduler.service shinken-poller.service shinken-reactionner.service shinken-receiver.service

%files
%license COPYING
%{_prefix}/bin/shinken*
%{_prefix}/lib/shinken/
%{_unitdir}/shinken-*.service
%{_prefix}/lib/tmpfiles.d/shinken.conf
%config(noreplace) /etc/logrotate.d/shinken
%config(noreplace) /etc/shinken/
/usr/share/man/man8/shinken-*.8.gz
%dir /var/lib/shinken
%dir /var/log/shinken

%changelog
* Sat Dec 19 2026 Shinken Developers <shinken-devel@lists.sourceforge.net> - 3.0.0~rc1-1
- Initial packaged release: self-contained CPython 3.12 runtime,
  dependencies pinned and hash-verified from uv.lock, systemd units,
  tmpfiles.d and logrotate configuration.
