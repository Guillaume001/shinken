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

    shinken install --local <module.zip> [--dest DIR] [--force]

A module zip carries a ``package.json`` (with at least a ``name``) and the
module code (a ``module/`` package exposing ``get_instance``/``properties``).
It is extracted into the modules directory that the daemons load from
(``modules_dir``, /usr/lib/shinken/modules in the packages).
"""

import argparse
import json
import os
import re
import shutil
import sys
import zipfile

# Default modules directory, matching the modules_dir the packages configure
# (packaging/stage.sh rewrites modules_dir to $PREFIX/modules).
DEFAULT_MODULES_DIR = '/usr/lib/shinken/modules'


class CliError(Exception):
    """A user-facing error: printed without a traceback."""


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
    # shallowest path first
    candidates.sort(key=lambda n: n.count('/'))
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
    """Yield (arcname_inside_module, ZipInfo) for members under ``prefix``.

    Rejects anything that would escape the target directory (path traversal).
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
        # path traversal guard
        norm = os.path.normpath(rel)
        if norm.startswith('..') or os.path.isabs(norm) or norm.startswith('/'):
            raise CliError('unsafe path in zip: %r' % name)
        yield rel, info


def _module_dir_name(name):
    """Turn a package.json ``name`` into a valid Python import identifier.

    The install directory name is used as the module's import name by
    ModulesManager (``import_module('<dir>.module')``), so it must be a
    valid identifier: dashes and other invalid characters become
    underscores (e.g. ``logstore-sqlite`` -> ``logstore_sqlite``).
    """
    ident = re.sub(r'\W', '_', name)
    if ident and ident[0].isdigit():
        ident = '_' + ident
    if not ident.isidentifier():
        raise CliError('module name %r is not a valid Python identifier' % name)
    return ident


def cmd_install_local(args):
    zippath = args.zipfile
    dest_root = args.dest or DEFAULT_MODULES_DIR

    if not os.path.isfile(zippath):
        raise CliError('no such file: %s' % zippath)
    if not zipfile.is_zipfile(zippath):
        raise CliError('not a zip file: %s' % zippath)

    with zipfile.ZipFile(zippath) as zf:
        prefix, meta = _read_package_json(zf)
        name = meta['name']
        dest_dir = os.path.join(dest_root, _module_dir_name(name))

        if os.path.exists(dest_dir):
            if not args.force:
                raise CliError('module %r is already installed in %s '
                               '(use --force to overwrite)' % (name, dest_dir))
            shutil.rmtree(dest_dir)

        try:
            os.makedirs(dest_dir, exist_ok=True)
        except PermissionError:
            raise CliError('cannot write to %s: root privileges required '
                           '(or use --dest)' % dest_root)

        count = 0
        for rel, info in _safe_members(zf, prefix):
            target = os.path.join(dest_dir, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            count += 1

    print('Installed module %s %s into %s (%d files)' % (
        name, meta.get('version', ''), dest_dir, count))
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
    install.add_argument('--dest', metavar='DIR', default=None,
                         help='modules directory (default: %s)' % DEFAULT_MODULES_DIR)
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
