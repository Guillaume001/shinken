#!/usr/bin/env python3
# Copyright (C) 2009-2024:
#    Shinken development team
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

# Tests for the shinken CLI (shinken.cli), focused on local module
# installation from a zip file.

import json
import os
import shutil
import tempfile
import unittest
import zipfile

# import the shinken library from the parent directory
import __import_shinken
del __import_shinken

from shinken.cli import (main, _read_shinken_config, _default_install_dirs,
                         DEFAULT_MODULES_DIR, DEFAULT_ETC_DIR)


def _make_zip(path, files, root=None):
    """Create a zip at ``path`` from a {arcname: content} dict.

    If ``root`` is given, every arcname is prefixed with ``root/`` to
    simulate a zip holding a single top-level folder.
    """
    with zipfile.ZipFile(path, 'w') as zf:
        for arcname, content in files.items():
            name = '%s/%s' % (root, arcname) if root else arcname
            zf.writestr(name, content)


class TestCliInstallLocal(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='shinken-cli-test-')
        self.modules_dir = os.path.join(self.tmpdir, 'modules')
        self.etc_dir = os.path.join(self.tmpdir, 'etc')
        self.zip = os.path.join(self.tmpdir, 'module.zip')
        # a module zip: code in module/, config in etc/modules/, package.json
        self.files = {
            'package.json': json.dumps({'name': 'dummy', 'version': '1.0'}),
            'module/__init__.py': 'from .module import get_instance, properties\n',
            'module/module.py': '# code\n',
            'etc/modules/dummy.cfg': 'define module { module_name dummy }\n',
        }

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _install(self, *extra):
        return main(['install', '--local', self.zip,
                     '--modules-dir', self.modules_dir,
                     '--etc-dir', self.etc_dir] + list(extra))

    def test_install_splits_code_and_config(self):
        _make_zip(self.zip, self.files)
        self.assertEqual(0, self._install())
        # code: contents of module/ copied FLAT into modules_dir/<name>/
        moddir = os.path.join(self.modules_dir, 'dummy')
        self.assertTrue(os.path.isfile(os.path.join(moddir, '__init__.py')))
        self.assertTrue(os.path.isfile(os.path.join(moddir, 'module.py')))
        # no nested module/ subdirectory
        self.assertFalse(os.path.exists(os.path.join(moddir, 'module')))
        # config: etc/ merged into etc_dir, so etc/modules/x.cfg -> etc_dir/modules/x.cfg
        self.assertTrue(os.path.isfile(os.path.join(self.etc_dir, 'modules', 'dummy.cfg')))

    def test_install_zip_with_top_level_folder(self):
        _make_zip(self.zip, self.files, root='dummy-1.0')
        self.assertEqual(0, self._install())
        moddir = os.path.join(self.modules_dir, 'dummy')
        self.assertTrue(os.path.isfile(os.path.join(moddir, 'module.py')))
        self.assertFalse(os.path.exists(os.path.join(moddir, 'dummy-1.0')))

    def test_install_sanitizes_name(self):
        files = dict(self.files)
        files['package.json'] = json.dumps({'name': 'logstore-sqlite', 'version': '1.0'})
        _make_zip(self.zip, files)
        self.assertEqual(0, self._install())
        self.assertTrue(os.path.isdir(os.path.join(self.modules_dir, 'logstore_sqlite')))
        self.assertFalse(os.path.exists(os.path.join(self.modules_dir, 'logstore-sqlite')))

    def test_reinstall_requires_force(self):
        _make_zip(self.zip, self.files)
        self.assertEqual(0, self._install())
        self.assertEqual(1, self._install())           # without --force fails
        self.assertEqual(0, self._install('--force'))  # with --force succeeds

    def test_missing_file(self):
        self.assertEqual(1, main(['install', '--local',
                                  os.path.join(self.tmpdir, 'nope.zip'),
                                  '--modules-dir', self.modules_dir,
                                  '--etc-dir', self.etc_dir]))

    def test_not_a_zip(self):
        notazip = os.path.join(self.tmpdir, 'notazip.zip')
        with open(notazip, 'w') as f:
            f.write('this is not a zip')
        self.assertEqual(1, main(['install', '--local', notazip,
                                  '--modules-dir', self.modules_dir,
                                  '--etc-dir', self.etc_dir]))

    def test_missing_package_json(self):
        _make_zip(self.zip, {'module/module.py': '# code\n'})
        self.assertEqual(1, self._install())

    def test_path_traversal_rejected(self):
        evil = os.path.join(self.tmpdir, 'evil.zip')
        _make_zip(evil, {
            'package.json': json.dumps({'name': 'evil'}),
            'module/__init__.py': '# x',
            '../../escaped.txt': 'pwned',
        })
        self.assertEqual(1, self._install())
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, 'escaped.txt')))


class TestCliConfigDefaults(unittest.TestCase):
    """modules_dir / etc_dir defaults read from the shinken config file."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='shinken-cli-test-')
        self.etc_dir = os.path.join(self.tmpdir, 'etc')
        os.makedirs(self.etc_dir)
        self.config = os.path.join(self.etc_dir, 'shinken.cfg')
        self.modules_dir = os.path.join(self.tmpdir, 'modules-from-config')

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_config(self, content):
        with open(self.config, 'w') as f:
            f.write(content)

    def test_parse_config_file(self):
        self._write_config('\n'.join([
            '# a comment',
            '',
            'workdir=/var/lib/shinken',
            'modules_dir = %s ' % self.modules_dir,
            '# modules_dir=/ignored/commented',
            'foo=bar=baz',
            '',
        ]))
        settings = _read_shinken_config(self.config)
        self.assertEqual(self.modules_dir, settings['modules_dir'])
        self.assertEqual('/var/lib/shinken', settings['workdir'])
        # only the first '=' splits key from value
        self.assertEqual('bar=baz', settings['foo'])
        # commented out settings are ignored
        self.assertNotIn('/ignored/commented', settings.values())

    def test_defaults_read_from_config(self):
        self._write_config('modules_dir=%s\n' % self.modules_dir)
        modules_dir, etc_dir = _default_install_dirs(self.config)
        self.assertEqual(self.modules_dir, modules_dir)
        # etc dir is deduced from the location of the shinken.cfg read
        self.assertEqual(self.etc_dir, etc_dir)

    def test_defaults_fallback_when_config_absent(self):
        absent = os.path.join(self.tmpdir, 'no-such-dir', 'shinken.cfg')
        modules_dir, etc_dir = _default_install_dirs(absent)
        self.assertEqual(DEFAULT_MODULES_DIR, modules_dir)
        self.assertEqual(DEFAULT_ETC_DIR, etc_dir)

    def test_defaults_fallback_when_modules_dir_missing(self):
        self._write_config('workdir=/var/lib/shinken\n')
        modules_dir, etc_dir = _default_install_dirs(self.config)
        self.assertEqual(DEFAULT_MODULES_DIR, modules_dir)
        # the config file was read: etc dir is still its dirname
        self.assertEqual(self.etc_dir, etc_dir)

    def test_parse_missing_file_returns_empty(self):
        self.assertEqual({}, _read_shinken_config(
            os.path.join(self.tmpdir, 'nope.cfg')))

    def _make_zip(self):
        zip_path = os.path.join(self.tmpdir, 'module.zip')
        _make_zip(zip_path, {
            'package.json': json.dumps({'name': 'dummy', 'version': '1.0'}),
            'module/__init__.py': '# code\n',
            'etc/modules/dummy.cfg': 'define module { module_name dummy }\n',
        })
        return zip_path

    def test_install_uses_config_defaults(self):
        # no --modules-dir / --etc-dir: both come from the config file
        self._write_config('modules_dir=%s\n' % self.modules_dir)
        zip_path = self._make_zip()
        rc = main(['install', '--local', zip_path, '--config', self.config])
        self.assertEqual(0, rc)
        self.assertTrue(os.path.isfile(
            os.path.join(self.modules_dir, 'dummy', '__init__.py')))
        # config merged into the directory holding the shinken.cfg read
        self.assertTrue(os.path.isfile(
            os.path.join(self.etc_dir, 'modules', 'dummy.cfg')))

    def test_install_flags_override_config(self):
        # --modules-dir / --etc-dir always win over the config file
        self._write_config('modules_dir=%s\n' % self.modules_dir)
        zip_path = self._make_zip()
        other_modules = os.path.join(self.tmpdir, 'modules-override')
        other_etc = os.path.join(self.tmpdir, 'etc-override')
        rc = main(['install', '--local', zip_path, '--config', self.config,
                   '--modules-dir', other_modules, '--etc-dir', other_etc])
        self.assertEqual(0, rc)
        self.assertTrue(os.path.isfile(
            os.path.join(other_modules, 'dummy', '__init__.py')))
        self.assertTrue(os.path.isfile(
            os.path.join(other_etc, 'modules', 'dummy.cfg')))
        self.assertFalse(os.path.exists(
            os.path.join(self.modules_dir, 'dummy')))


if __name__ == '__main__':
    unittest.main()
