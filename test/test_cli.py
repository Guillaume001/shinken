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

from shinken.cli import main, CliError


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
        self.dest = os.path.join(self.tmpdir, 'modules')
        self.zip = os.path.join(self.tmpdir, 'module.zip')
        self.files = {
            'package.json': json.dumps({'name': 'dummy', 'version': '1.0'}),
            'module/__init__.py': '# init\n',
            'module/module.py': '# code\n',
        }

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _install(self, *extra):
        return main(['install', '--local', self.zip, '--dest', self.dest] + list(extra))

    def test_install_flat_zip(self):
        _make_zip(self.zip, self.files)
        self.assertEqual(0, self._install())
        moddir = os.path.join(self.dest, 'dummy')
        self.assertTrue(os.path.isfile(os.path.join(moddir, 'package.json')))
        self.assertTrue(os.path.isfile(os.path.join(moddir, 'module', 'module.py')))

    def test_install_sanitizes_name(self):
        # a name that is not a valid Python identifier (dashes) must be
        # turned into a valid one for the install directory, because the
        # directory name is used as the module's import name.
        files = dict(self.files)
        files['package.json'] = json.dumps({'name': 'logstore-sqlite', 'version': '1.0'})
        _make_zip(self.zip, files)
        self.assertEqual(0, self._install())
        self.assertTrue(os.path.isdir(os.path.join(self.dest, 'logstore_sqlite')))
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'logstore-sqlite')))

    def test_install_zip_with_top_level_folder(self):
        # a single root folder in the zip must be stripped transparently
        _make_zip(self.zip, self.files, root='dummy-1.0')
        self.assertEqual(0, self._install())
        moddir = os.path.join(self.dest, 'dummy')
        # no doubled dummy-1.0/ folder
        self.assertTrue(os.path.isfile(os.path.join(moddir, 'module', 'module.py')))
        self.assertFalse(os.path.exists(os.path.join(moddir, 'dummy-1.0')))

    def test_reinstall_requires_force(self):
        _make_zip(self.zip, self.files)
        self.assertEqual(0, self._install())
        # second install without --force must fail
        self.assertEqual(1, self._install())
        # with --force it succeeds
        self.assertEqual(0, self._install('--force'))

    def test_missing_file(self):
        self.assertEqual(1, main(['install', '--local',
                                  os.path.join(self.tmpdir, 'nope.zip'),
                                  '--dest', self.dest]))

    def test_not_a_zip(self):
        notazip = os.path.join(self.tmpdir, 'notazip.zip')
        with open(notazip, 'w') as f:
            f.write('this is not a zip')
        self.assertEqual(1, main(['install', '--local', notazip, '--dest', self.dest]))

    def test_missing_package_json(self):
        _make_zip(self.zip, {'module/module.py': '# code\n'})
        self.assertEqual(1, self._install())

    def test_path_traversal_rejected(self):
        evil = os.path.join(self.tmpdir, 'evil.zip')
        _make_zip(evil, {
            'package.json': json.dumps({'name': 'evil'}),
            '../../escaped.txt': 'pwned',
        })
        self.assertEqual(1, main(['install', '--local', evil, '--dest', self.dest]))
        # nothing may be written outside the target directory
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, 'escaped.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'escaped.txt')))


if __name__ == '__main__':
    unittest.main()
