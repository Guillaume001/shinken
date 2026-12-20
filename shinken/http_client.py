#!/usr/bin/env python3

# -*- coding: utf-8 -*-
#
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


"""HTTP client for inter-daemon communication, built on requests.

History: this module used pycurl (libcurl C bindings). It was rewritten on
requests (pure Python, urllib3) per user arbitration, to drop the libcurl C
dependency and its CVE surface while preserving the exact caller contract:

- get()/put() return the raw response body as bytes;
- any connection error or non-200 status raises HTTPException (the previous
  pycurl FAILONERROR + explicit status check behavior);
- one reused requests.Session per client preserves keep-alive for the big
  brok transfers (equivalent of the previously reused Curl handles);
- SSL verification is DISABLED unless strong_ssl is set, like the previous
  VERIFYPEER=0/VERIFYHOST=0 defaults, so deployments with self-signed
  certificates keep working. When strong_ssl is set, certificates are
  verified against the system CA bundle (no per-client CA file was ever
  wired in the pycurl version either);
- redirects are followed for all methods (allow_redirects=True), like
  pycurl FOLLOWLOCATION=1.

Removed dead code: post() (it referenced an unimported serialize() and was
never called), set_proxy() (never called), FileReader (pycurl upload
callback) and the Expect: 100-continue header (not needed with requests).
"""

from urllib.parse import urlencode

import requests
import urllib3

from shinken.bin import VERSION
from shinken.log import logger
from shinken.misc import sharedsecret

REQUESTS_VERSION = requests.__version__


class HTTPException(Exception):
    pass


class HTTPClient(object):
    def __init__(self, address='', port=0, use_ssl=False, timeout=3,
                 data_timeout=120, uri='', strong_ssl=False, proxy='',
                 token=None):
        self.address = address
        self.port = port
        self.timeout = timeout
        self.data_timeout = data_timeout

        # Inter-daemon authentication token (X-Shinken-Token header).
        # None means "use the process-wide default token" (set by
        # Daemon.setup_daemon); '' explicitly sends no header.
        if token is None:
            token = sharedsecret.get_default_token()
        self.token = token

        if not uri:
            if use_ssl:
                self.uri = "https://%s:%s/" % (self.address, self.port)
            else:
                self.uri = "http://%s:%s/" % (self.address, self.port)
        else:
            self.uri = uri

        # One reused Session per client: urllib3 pools connections per
        # host, which preserves the keep-alive behavior of the previous
        # reused Curl handles for the big brok transfers.
        self.session = requests.Session()
        headers = {
            'User-Agent': 'shinken:%s requests:%s' % (VERSION, REQUESTS_VERSION),
            'Keep-Alive': '300',
            'Connection': 'Keep-Alive',
        }
        # Inter-daemon authentication header (empty token = no header).
        if self.token:
            headers[sharedsecret.HEADER_NAME] = self.token
        self.session.headers.update(headers)

        # SSL: like the previous pycurl defaults (VERIFYPEER=0/VERIFYHOST=0),
        # certificates are NOT verified unless strong_ssl is set, so that
        # deployments with self-signed certificates keep working. When
        # strong_ssl is set, verification uses the system CA bundle (no
        # per-client CA file was wired in the pycurl version either).
        if strong_ssl:
            self.session.verify = True
        else:
            self.session.verify = False
            # Silence the urllib3 warning for unverified HTTPS requests:
            # skipping verification is the documented, intentional default
            # here (same as the previous pycurl behavior).
            urllib3.disable_warnings(
                urllib3.exceptions.InsecureRequestWarning)

        if proxy:
            self.session.proxies = {'http': proxy, 'https': proxy}

    def _timeout(self, wait):
        # pycurl used CONNECTTIMEOUT=self.timeout always, and TIMEOUT=
        # timeout (short wait) or data_timeout (long wait). requests takes
        # a (connect, read) tuple: same values.
        read_timeout = self.timeout if wait == 'short' else self.data_timeout
        return (self.timeout, read_timeout)

    def _check_response(self, response):
        """Preserve the pycurl contract: any non-200 status raises
        HTTPException (FAILONERROR + explicit status check)."""
        if response.status_code != 200:
            logger.error("There was a critical error : %s",
                         response.content.decode('utf-8', 'replace'))
            raise HTTPException('Connection error to %s : %s'
                                % (self.uri, response.status_code))

    # Try to get an URI path
    def get(self, path, args={}, wait='short'):
        url = self.uri + path + '?' + urlencode(args)
        try:
            response = self.session.get(
                url, timeout=self._timeout(wait), allow_redirects=True)
        except requests.exceptions.RequestException as exp:
            raise HTTPException('Connection error to %s : %s'
                                % (self.uri, exp))
        self._check_response(response)
        return response.content

    # Try to put an URI path
    def put(self, path, content, wait='short'):
        url = self.uri + path
        try:
            response = self.session.put(
                url, data=content, timeout=self._timeout(wait),
                allow_redirects=True)
        except requests.exceptions.RequestException as exp:
            raise HTTPException('Connection error to %s : %s'
                                % (self.uri, exp))
        self._check_response(response)
        return response.content
