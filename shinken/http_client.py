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
- SSL verification is ON by default (system CA bundle, or the ca_cert
  file when provided): verify_ssl=False / config tls_verify=0 is an
  explicit, loudly-logged opt-out for self-signed certificate
  deployments (migration escape hatch). TLS 1.3 only is enforced on
  HTTPS connections (minimum_version = maximum_version = TLSv1_3);
- redirects are NOT followed (allow_redirects=False): the
  X-Shinken-Token header is set at session level, so every request
  carries the inter-daemon secret, and requests only strips
  Authorization/Cookie on cross-origin redirects -- following a
  redirect would leak the token to the redirect target (audit finding
  F2). Inter-daemon calls are direct daemon-to-daemon HTTP on fixed
  ports: no legitimate redirect exists, and a 3xx answer now raises
  HTTPException loudly instead of being silently followed.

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


class _TLS13Adapter(requests.adapters.HTTPAdapter):
    """HTTPAdapter mounting a caller-provided SSLContext on the pool.

    Used to enforce TLS 1.3 only (minimum_version = maximum_version =
    TLSv1_3) on inter-daemon HTTPS connections, on every OS whose
    OpenSSL supports TLS 1.3 (OpenSSL >= 1.1.1: AlmaLinux 8/9/10,
    Debian 12/13).
    """

    def __init__(self, ssl_context, *args, **kwargs):
        self._ssl_context = ssl_context
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs['ssl_context'] = self._ssl_context
        return super().init_poolmanager(connections, maxsize, block=block,
                                        **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        kwargs['ssl_context'] = self._ssl_context
        return super().proxy_manager_for(proxy, **kwargs)


class HTTPClient(object):
    def __init__(self, address='', port=0, use_ssl=False, timeout=3,
                 data_timeout=120, uri='', verify_ssl=True, ca_cert='',
                 proxy='', token=None):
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

        # TLS hardening (security audit finding
        # "shinken-http-client-tls-no-peer-verification" + TLS 1.3
        # arbitration):
        # - certificate verification is ON by default: system CA bundle,
        #   or the ca_cert file when provided (ca_cert is now wired; no
        #   CA file was ever wired in the pycurl version);
        # - verify_ssl=False is an EXPLICIT opt-out (config property
        #   tls_verify=0), logged as a WARNING: it is the documented
        #   migration escape hatch for deployments with self-signed
        #   certificates, not the default anymore;
        # - TLS 1.3 only: a dedicated adapter mounts an SSLContext with
        #   minimum_version = maximum_version = TLSv1_3, so TLS 1.2 and
        #   older are refused on inter-daemon links.
        if use_ssl:
            self._configure_tls(verify_ssl, ca_cert)
        else:
            self.session.verify = False

        if proxy:
            self.session.proxies = {'http': proxy, 'https': proxy}

    def _configure_tls(self, verify_ssl, ca_cert):
        """Build the TLS 1.3-only SSLContext and mount it on the session."""
        import ssl

        if verify_ssl:
            # Verification ON: system CA bundle, plus the configured CA
            # file when provided (typically the local CA generated by
            # packaging/gen-certs.sh).
            context = ssl.create_default_context(cafile=ca_cert or None)
            self.session.verify = ca_cert or True
        else:
            # Explicit opt-out (tls_verify=0): migration escape hatch for
            # self-signed certificates. Loudly logged, never silent.
            logger.warning(
                "HTTPClient: TLS certificate verification is DISABLED "
                "(verify_ssl=False / tls_verify=0). This is a migration "
                "escape hatch for self-signed certificates; a MITM can "
                "impersonate daemons and capture the X-Shinken-Token "
                "header. Re-enable verification (tls_verify=1) as soon as "
                "possible.")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            self.session.verify = False
            urllib3.disable_warnings(
                urllib3.exceptions.InsecureRequestWarning)

        # TLS 1.3 only: refuse TLS 1.2 and older on inter-daemon links.
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.maximum_version = ssl.TLSVersion.TLSv1_3
        self.session.mount('https://', _TLS13Adapter(context))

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
            # Do NOT follow redirects: the session carries the
            # X-Shinken-Token header and requests does not strip custom
            # headers on cross-origin redirects (token leak, audit F2).
            # A 3xx answer raises HTTPException via _check_response.
            response = self.session.get(
                url, timeout=self._timeout(wait), allow_redirects=False)
        except requests.exceptions.RequestException as exp:
            raise HTTPException('Connection error to %s : %s'
                                % (self.uri, exp))
        self._check_response(response)
        return response.content

    # Try to put an URI path
    def put(self, path, content, wait='short'):
        url = self.uri + path
        try:
            # Do NOT follow redirects (token leak on cross-origin
            # redirect, audit F2 -- see get()).
            response = self.session.put(
                url, data=content, timeout=self._timeout(wait),
                allow_redirects=False)
        except requests.exceptions.RequestException as exp:
            raise HTTPException('Connection error to %s : %s'
                                % (self.uri, exp))
        self._check_response(response)
        return response.content
