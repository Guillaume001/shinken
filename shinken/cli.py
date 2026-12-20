#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright (C) 2009-2024:
#     Shinken development team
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

"""Shinken command-line tool.

Provides local module management, independent of any remote service:

    shinken install --local <module.zip> [--modules-dir DIR] [--etc-dir DIR] [--force]

A module zip carries a ``package.json`` (with at least a ``name``), the
module code in ``module/`` and its configuration in ``etc/``. Installation
splits the two, the same way the historical Shinken CLI did:

* the **contents** of ``module/`` are copied flat into
  ``<modules-dir>/<name>/`` (default: the ``modules_dir`` setting of
  the shinken configuration file, else ``/var/lib/shinken/modules``),
  which is the directory the daemons load modules from
  (``modules_dir``);
* the **contents** of ``etc/`` are merged into ``<etc-dir>/`` (default:
  the directory holding the shinken configuration file, else
  ``/etc/shinken``), so ``etc/modules/foo.cfg`` lands in
  ``/etc/shinken/modules/foo.cfg`` where ``cfg_dir=modules`` reads it.

Both defaults can be overridden with ``--modules-dir`` / ``--etc-dir``,
and the configuration file read for the defaults can be overridden
with ``--config``.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

# Default installation roots, matching what the daemons use by default
# (daemon.py find_modules_path) and where cfg_dir reads configuration.
DEFAULT_MODULES_DIR = '/var/lib/shinken/modules'
DEFAULT_ETC_DIR = '/etc/shinken'
# Shinken main configuration file, read for the modules_dir setting.
DEFAULT_CONFIG_FILE = '/etc/shinken/shinken.cfg'


class CliError(Exception):
    """A user-facing error: printed without a traceback."""


def _read_shinken_config(path):
    """Parse a shinken configuration file into a ``{key: value}`` dict.

    Simple line-by-line parser: blank lines and ``#`` comments are
    ignored, whitespace around keys and values is stripped, and only
    the first ``=`` of a line splits key from value. Returns an empty
    dict when the file does not exist or cannot be read.
    """
    settings = {}
    try:
        with open(path, 'r') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, _, value = line.partition('=')
                settings[key.strip()] = value.strip()
    except OSError:
        pass
    return settings


def _default_install_dirs(config_path):
    """Return the default ``(modules_dir, etc_dir)`` from the shinken config.

    ``modules_dir`` is the ``modules_dir=`` setting of the configuration
    file at ``config_path``; ``etc_dir`` is the directory holding that
    file. When the file is absent (or defines no ``modules_dir``), the
    built-in defaults are used instead.
    """
    if os.path.isfile(config_path):
        settings = _read_shinken_config(config_path)
        modules_dir = settings.get('modules_dir') or DEFAULT_MODULES_DIR
        etc_dir = os.path.dirname(os.path.abspath(config_path))
    else:
        modules_dir = DEFAULT_MODULES_DIR
        etc_dir = DEFAULT_ETC_DIR
    return modules_dir, etc_dir


def _read_package_json(zf):
    """Return (prefix, metadata) for the module described by this zip.

    ``prefix`` is the directory inside the zip that contains package.json
    ('' when package.json sits at the zip root). The shallowest package.json
    wins so a single top-level folder in the zip is handled transparently.
    """
    candidates = [n for n in zf.namelist()
                  if os.path.basename(n) == 'package.json' and not n.endswith('/')]
    if not candidates:
        raise CliError('no package.json found in the zip: not a shinken module?')
    candidates.sort(key=lambda n: n.count('/'))  # shallowest path first
    pkg_name = candidates[0]
    prefix = os.path.dirname(pkg_name)
    try:
        meta = json.loads(zf.read(pkg_name).decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as err:
        raise CliError('invalid package.json in the zip: %s' % err)
    if not meta.get('name'):
        raise CliError('package.json has no "name" field')
    return prefix, meta


def _safe_members(zf, prefix):
    """Yield (relative_path, ZipInfo) for members under ``prefix``.

    ``relative_path`` is relative to ``prefix``. Rejects anything that would
    escape the target directory (path traversal).
    """
    prefix = prefix.rstrip('/') + '/' if prefix else ''
    for info in zf.infolist():
        name = info.filename
        if prefix:
            if not name.startswith(prefix):
                continue
            rel = name[len(prefix):]
        else:
            rel = name
        if not rel or rel.endswith('/'):
            continue  # directory entry or the prefix root itself
        norm = os.path.normpath(rel)
        if norm.startswith('..') or os.path.isabs(norm):
            raise CliError('unsafe path in zip: %r' % name)
        yield rel, info


def _module_dir_name(name):
    """Turn a package.json ``name`` into a valid Python import identifier.

    The install directory name is used as the module's import name by
    ModulesManager, so it must be a valid identifier: dashes and other
    invalid characters become underscores (``logstore-sqlite`` ->
    ``logstore_sqlite``).
    """
    ident = re.sub(r'\W', '_', name)
    if ident and ident[0].isdigit():
        ident = '_' + ident
    if not ident.isidentifier():
        raise CliError('module name %r is not a valid Python identifier' % name)
    return ident


def _extract_zip(zf, prefix, dest):
    """Extract the members under ``prefix`` into ``dest`` (path-traversal safe)."""
    count = 0
    for rel, info in _safe_members(zf, prefix):
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as src, open(target, 'wb') as dst:
            shutil.copyfileobj(src, dst)
        count += 1
    return count


def cmd_install_local(args):
    zippath = args.zipfile
    # Destination defaults come from the shinken configuration file;
    # --modules-dir / --etc-dir always override them.
    config_path = getattr(args, 'config', None) or DEFAULT_CONFIG_FILE
    default_modules_dir, default_etc_dir = _default_install_dirs(config_path)
    modules_dir = args.modules_dir or default_modules_dir
    etc_dir = args.etc_dir or default_etc_dir

    if not os.path.isfile(zippath):
        raise CliError('no such file: %s' % zippath)
    if not zipfile.is_zipfile(zippath):
        raise CliError('not a zip file: %s' % zippath)

    with zipfile.ZipFile(zippath) as zf:
        prefix, meta = _read_package_json(zf)
        name = meta['name']
        dir_name = _module_dir_name(name)

        with tempfile.TemporaryDirectory(prefix='shinken-install-') as tmpdir:
            _extract_zip(zf, prefix, tmpdir)

            # --- module code: contents of module/ copied flat into
            # --- <modules_dir>/<dir_name>/
            src_module = os.path.join(tmpdir, 'module')
            code_dest = os.path.join(modules_dir, dir_name)
            installed_code = False
            if os.path.isdir(src_module):
                if os.path.exists(code_dest):
                    if not args.force:
                        raise CliError('module %r is already installed in %s '
                                       '(use --force to overwrite)' % (name, code_dest))
                    shutil.rmtree(code_dest)
                try:
                    os.makedirs(modules_dir, exist_ok=True)
                    shutil.copytree(src_module, code_dest)
                except PermissionError:
                    raise CliError('cannot write to %s: root privileges required '
                                   '(or use --modules-dir)' % modules_dir)
                installed_code = True

            # --- configuration: contents of etc/ merged into <etc_dir>/
            src_etc = os.path.join(tmpdir, 'etc')
            installed_etc = False
            if os.path.isdir(src_etc):
                try:
                    os.makedirs(etc_dir, exist_ok=True)
                    # merge, overwriting only the files this module ships
                    shutil.copytree(src_etc, etc_dir, dirs_exist_ok=True)
                except PermissionError:
                    raise CliError('cannot write to %s: root privileges required '
                                   '(or use --etc-dir)' % etc_dir)
                installed_etc = True

    if not installed_code and not installed_etc:
        raise CliError('the zip has neither a module/ nor an etc/ directory: '
                       'not a shinken module?')

    print('Installed module %s %s' % (name, meta.get('version', '')))
    if installed_code:
        print('  code:     %s' % os.path.join(modules_dir, dir_name))
    if installed_etc:
        print('  config:   merged into %s' % etc_dir)
    print('Restart the daemon(s) that use it for the change to take effect.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='shinken',
        description='Shinken command-line tool (local module management).')
    sub = parser.add_subparsers(dest='command')

    install = sub.add_parser('install', help='Install a module')
    install.add_argument('--local', dest='zipfile', metavar='ZIPFILE',
                         help='install a module from a local zip file')
    install.add_argument('--modules-dir', metavar='DIR', default=None,
                         help='where module code goes (default: modules_dir of '
                              '%s, else %s)' % (DEFAULT_CONFIG_FILE, DEFAULT_MODULES_DIR))
    install.add_argument('--etc-dir', metavar='DIR', default=None,
                         help='where module configuration is merged (default: '
                              'the directory of %s, else %s)'
                              % (DEFAULT_CONFIG_FILE, DEFAULT_ETC_DIR))
    install.add_argument('--config', metavar='FILE', default=DEFAULT_CONFIG_FILE,
                         help='shinken configuration file read for the default '
                              'directories (default: %s)' % DEFAULT_CONFIG_FILE)
    install.add_argument('--force', action='store_true',
                         help='overwrite an already installed module')

    args = parser.parse_args(argv)

    try:
        if args.command == 'install':
            if not args.zipfile:
                raise CliError('install requires --local <zipfile> '
                               '(only local installation is supported)')
            return cmd_install_local(args)
    except CliError as err:
        print('shinken: error: %s' % err, file=sys.stderr)
        return 1

    parser.print_help()
    return 0 if args.command is None else 1


if __name__ == '__main__':
    sys.exit(main())
