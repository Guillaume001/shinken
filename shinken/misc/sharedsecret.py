# -*- coding: utf-8 -*-

# Copyright (C) 2009-2026:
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

"""Shared secret management for inter-daemon HTTP authentication.

All Shinken daemons authenticate each other with a shared token sent in
the ``X-Shinken-Token`` HTTP header. The token lives in a file (never in
the configuration files themselves) so that it can be deployed with
restricted permissions and rotated independently:

* default path: ``/etc/shinken/shared_secret``
* generated at package installation time by
  ``/usr/lib/shinken/gen-shared-secret.sh`` (rpm %post / debian postinst)
* permissions: 0640 root:nagios (daemons run as nagios and only need read)

Path resolution order (:func:`resolve_token_path`):

1. explicit configuration (``shared_secret_file`` ini/Config property)
2. ``SHINKEN_SHARED_SECRET_FILE`` environment variable (used by the test
   suite and container deployments)
3. the default path

A process-wide default token (:func:`set_default_token` /
:func:`get_default_token`) is set by each daemon at startup
(``Daemon.setup_daemon``) so that client objects which have no access to
the daemon configuration (e.g. ``SatelliteLink`` items on the arbiter
side, the ``Scheduler`` object) still send the token.
"""

import os
import secrets

from shinken.log import logger

DEFAULT_SHARED_SECRET_FILE = '/etc/shinken/shared_secret'
ENV_VAR = 'SHINKEN_SHARED_SECRET_FILE'
HEADER_NAME = 'X-Shinken-Token'

# Process-wide default token, set once by Daemon.setup_daemon().
_default_token = ''


def resolve_token_path(configured_path=None):
    """Resolve the shared secret file path.

    Order: explicit configuration > SHINKEN_SHARED_SECRET_FILE environment
    variable > default path.
    """
    if configured_path:
        return configured_path
    env_path = os.environ.get(ENV_VAR)
    if env_path:
        return env_path
    return DEFAULT_SHARED_SECRET_FILE


def load_token(configured_path=None):
    """Read the shared token from its file.

    Returns '' when the file is missing or unreadable: the caller then
    runs in fail-closed mode (server refuses non-exempt endpoints) or
    sends no header (client).
    """
    path = resolve_token_path(configured_path)
    try:
        with open(path, 'r') as f:
            token = f.read().strip()
    except (IOError, OSError) as exp:
        logger.warning('Cannot read shared secret file %s: %s. '
                       'Inter-daemon HTTP authentication is disabled '
                       '(fail-closed on servers).', path, exp)
        return ''
    if not token:
        logger.warning('Shared secret file %s is empty. '
                       'Inter-daemon HTTP authentication is disabled '
                       '(fail-closed on servers).', path)
        return ''
    return token


def ensure_token_file(path=None):
    """Create the shared secret file with a random token if missing.

    Used by the packaging post-install scripts. Never overwrites an
    existing file. Returns the path.
    """
    path = resolve_token_path(path)
    if os.path.exists(path):
        return path
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    # 32 random bytes, hex encoded (64 chars).
    token = secrets.token_hex(32)
    # Create with restricted permissions from the start (no window where
    # the secret is world-readable).
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        os.write(fd, token.encode('ascii') + b'\n')
    finally:
        os.close(fd)
    try:
        import grp
        os.chown(path, 0, grp.getgrnam('nagios').gr_gid)
    except (KeyError, OSError, ImportError):
        # Best effort only: the packaging scriptlet fixes ownership.
        pass
    return path


def set_default_token(token):
    """Set the process-wide default token (called by Daemon.setup_daemon)."""
    global _default_token
    _default_token = token or ''


def get_default_token():
    """Get the process-wide default token ('' when unset)."""
    return _default_token
