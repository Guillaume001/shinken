#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright (C) 2009-2014:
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

# Python 3.14 changed the default multiprocessing start method on Linux
# from 'fork' to 'forkserver'. Shinken passes live objects (http daemon,
# locks, local functions) to its child processes and relies on fork
# semantics, so we explicitly keep the 'fork' start method when available.
import os as _os
import sys as _sys

if _os.name == 'posix' and _sys.version_info >= (3, 14):
    import multiprocessing as _multiprocessing
    if _multiprocessing.get_start_method(allow_none=True) is None \
            and 'fork' in _multiprocessing.get_all_start_methods():
        _multiprocessing.set_start_method('fork')
