#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright (C) 2009-2026:
#    Gabes Jean, naparuba@gmail.com
#    Gerhard Lausser, Gerhard.Lausser@consol.de
#    Gregory Starck, g.starck@gmail.com
#    Hartmut Goebel, h.goebel@goebel-consult.de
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

"""Unit tests for shinken.misc.sharedsecret (inter-daemon auth helper)."""

import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shinken.misc import sharedsecret


class TestResolveTokenPath(unittest.TestCase):

    def setUp(self):
        self._saved_env = os.environ.get(sharedsecret.ENV_VAR)
        os.environ.pop(sharedsecret.ENV_VAR, None)

    def tearDown(self):
        if self._saved_env is None:
            os.environ.pop(sharedsecret.ENV_VAR, None)
        else:
            os.environ[sharedsecret.ENV_VAR] = self._saved_env

    def test_default_path(self):
        self.assertEqual(sharedsecret.DEFAULT_SHARED_SECRET_FILE,
                         sharedsecret.resolve_token_path())
        self.assertEqual(sharedsecret.DEFAULT_SHARED_SECRET_FILE,
                         sharedsecret.resolve_token_path(''))

    def test_explicit_path_wins(self):
        os.environ[sharedsecret.ENV_VAR] = '/env/path'
        self.assertEqual('/explicit/path',
                         sharedsecret.resolve_token_path('/explicit/path'))

    def test_env_var_used_when_no_config(self):
        os.environ[sharedsecret.ENV_VAR] = '/env/path'
        self.assertEqual('/env/path', sharedsecret.resolve_token_path())
        self.assertEqual('/env/path', sharedsecret.resolve_token_path(''))


class TestLoadToken(unittest.TestCase):

    def test_load_existing_token(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'secret')
            with open(path, 'w') as f:
                f.write('abc123\n')
            self.assertEqual('abc123', sharedsecret.load_token(path))

    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'does-not-exist')
            self.assertEqual('', sharedsecret.load_token(path))

    def test_empty_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'secret')
            open(path, 'w').close()
            self.assertEqual('', sharedsecret.load_token(path))

    def test_env_var_resolution(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'secret')
            with open(path, 'w') as f:
                f.write('envtoken')
            saved = os.environ.get(sharedsecret.ENV_VAR)
            os.environ[sharedsecret.ENV_VAR] = path
            try:
                self.assertEqual('envtoken', sharedsecret.load_token())
            finally:
                if saved is None:
                    os.environ.pop(sharedsecret.ENV_VAR, None)
                else:
                    os.environ[sharedsecret.ENV_VAR] = saved


class TestEnsureTokenFile(unittest.TestCase):

    def test_generates_random_token_with_restricted_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'sub', 'shared_secret')
            result = sharedsecret.ensure_token_file(path)
            self.assertEqual(path, result)
            with open(path) as f:
                token = f.read().strip()
            # 32 random bytes hex encoded = 64 chars
            self.assertEqual(64, len(token))
            int(token, 16)  # must be valid hex
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(0o640, mode)

    def test_never_overwrites_existing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'shared_secret')
            with open(path, 'w') as f:
                f.write('my-existing-token')
            sharedsecret.ensure_token_file(path)
            with open(path) as f:
                self.assertEqual('my-existing-token', f.read())

    def test_two_generated_tokens_differ(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path1 = os.path.join(tmpdir, 's1')
            path2 = os.path.join(tmpdir, 's2')
            sharedsecret.ensure_token_file(path1)
            sharedsecret.ensure_token_file(path2)
            with open(path1) as f:
                t1 = f.read()
            with open(path2) as f:
                t2 = f.read()
            self.assertNotEqual(t1, t2)


class TestDefaultToken(unittest.TestCase):

    def test_set_get_default_token(self):
        saved = sharedsecret.get_default_token()
        try:
            sharedsecret.set_default_token('tok123')
            self.assertEqual('tok123', sharedsecret.get_default_token())
            sharedsecret.set_default_token('')
            self.assertEqual('', sharedsecret.get_default_token())
            sharedsecret.set_default_token(None)
            self.assertEqual('', sharedsecret.get_default_token())
        finally:
            sharedsecret.set_default_token(saved)


if __name__ == '__main__':
    unittest.main()
