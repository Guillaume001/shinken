#!/usr/bin/env python3

# -*- coding: utf-8 -*-

# Copyright (C) 2009-2014:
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



import sys
import errno
import time
import socket
import select
import inspect
import json
import zlib
import base64
import hmac
import threading
import traceback
import io
import re
from bottle import abort

try:
    import ssl
except ImportError:
    ssl = None
    SSLAdapter = None
try:
    from OpenSSL import SSL
except ImportError:
    SSL = None
    SSLAdapter = None

try:
    from cheroot.wsgi import Server as CherryPyWSGIServer
except ImportError:
    CherryPyWSGIServer = None

# SSL adapter for the cheroot backend (pyOpenSSL based). Kept optional:
# without it the backend still works through server.ssl_certificate /
# server.ssl_private_key.
if CherryPyWSGIServer is not None and SSL is not None:
    try:
        from cheroot.ssl.pyopenssl import pyOpenSSLAdapter as SSLAdapter
    except ImportError:
        SSLAdapter = None

if CherryPyWSGIServer and SSLAdapter:
    # Create 'safe' SSL adapter by disabling SSLv2/SSLv3 and TLS 1.0/1.1/1.2
    # connections: only TLS 1.3 remains (security arbitration).
    class SafeSSLAdapter(SSLAdapter):
        def get_context(self):
            c = SSLAdapter.get_context(self)
            options = (SSL.OP_NO_SSLv2 | SSL.OP_NO_SSLv3)
            for flag in ('OP_NO_TLSv1', 'OP_NO_TLSv1_1', 'OP_NO_TLSv1_2'):
                options |= getattr(SSL, flag, 0)
            c.set_options(options)
            return c
else:
    SafeSSLAdapter = None

# TLS 1.3-only adapter for the cheroot builtin (python ssl) path: this is
# the path actually used when pyOpenSSL is not installed. Enforces
# minimum_version = maximum_version = TLSv1_3 on the server context.
if CherryPyWSGIServer is not None and ssl is not None:
    try:
        from cheroot.ssl.builtin import BuiltinSSLAdapter as _BuiltinSSLAdapter
    except ImportError:
        _BuiltinSSLAdapter = None

    if _BuiltinSSLAdapter is not None:
        class TLS13SSLAdapter(_BuiltinSSLAdapter):
            """cheroot builtin SSL adapter enforcing TLS 1.3 only."""

            def __init__(self, certificate, private_key,
                         certificate_chain=None, *args, **kwargs):
                super().__init__(certificate, private_key,
                                 certificate_chain, *args, **kwargs)
                self.context.minimum_version = ssl.TLSVersion.TLSv1_3
                self.context.maximum_version = ssl.TLSVersion.TLSv1_3
    else:
        TLS13SSLAdapter = None
else:
    TLS13SSLAdapter = None

from wsgiref import simple_server

# load global helper objects for logs and stats computation
from shinken.log import logger
from shinken.stats import statsmgr
from shinken.serializer import deserialize
from shinken.misc import sharedsecret
from shinken.safepickle import PICKLE_SAFE_REDUCED

# Let's load bottle! :)
import bottle
# Do not enable bottle debug mode: it renders full tracebacks in the
# HTTP error pages sent to clients.
bottle.debug(False)


class InvalidWorkDir(Exception):
    pass


class PortNotFree(Exception):
    pass


# The cheroot backend provides a HTTP 1.1 server, and so has KeepAlive.
# Historical note: the class names and the "cherrypy" http_backend config
# value are kept for configuration compatibility, but the server is
# cheroot.wsgi.Server (CherryPy itself is no longer a dependency).
class CherryPyServer(bottle.ServerAdapter):

    run_callback = None

    def run(self, handler):  # pragma: no cover
        daemon_thread_pool_size = self.options['daemon_thread_pool_size']
        server = CherryPyWSGIServer(
            (self.host, self.port),
            handler,
            numthreads=daemon_thread_pool_size,
            shutdown_timeout=1
        )
        logger.info('Initializing a cheroot backend with %d threads', daemon_thread_pool_size)
        use_ssl = self.options['use_ssl']
        ca_cert = self.options['ca_cert']
        ssl_cert = self.options['ssl_cert']
        ssl_key = self.options['ssl_key']
        if use_ssl:
            # TLS 1.3 only on inter-daemon HTTPS (security arbitration).
            # Prefer the builtin python-ssl adapter (always available with
            # cheroot), then the pyOpenSSL one, then cheroot defaults.
            if TLS13SSLAdapter is not None:
                server.ssl_adapter = TLS13SSLAdapter(ssl_cert, ssl_key,
                                                     ca_cert or None)
            elif SafeSSLAdapter is not None:
                server.ssl_adapter = SafeSSLAdapter(ssl_cert, ssl_key, ca_cert)
            else:
                server.ssl_certificate = ssl_cert
                server.ssl_private_key = ssl_key
        if CherryPyServer.run_callback is not None:
            CherryPyServer.run_callback(server)
        return server


class CherryPyBackend(object):
    def __init__(self, host, port, use_ssl, ca_cert, ssl_key,
                 ssl_cert, hard_ssl_name_check, daemon_thread_pool_size):
        self.port = port
        self.use_ssl = use_ssl
        self.srv = None

        try:
            def register_server(server):
                self.srv = server

            CherryPyServer.run_callback = staticmethod(register_server)

            bottle.run(
                host=host,
                port=port,
                server=CherryPyServer,
                quiet=False,
                use_ssl=use_ssl,
                ca_cert=ca_cert,
                ssl_key=ssl_key,
                ssl_cert=ssl_cert,
                daemon_thread_pool_size=daemon_thread_pool_size
            )
        except socket.error as exp:
            msg = "Error: Sorry, the port %d is not free: %s" % (self.port, exp)
            raise PortNotFree(msg)
        except Exception as e:
            # must be a problem with http workdir:
            raise InvalidWorkDir(e)


    # When call, it do not have a socket
    def get_sockets(self):
        return []


    # Only close the listening socket, without stopping the server.
    # Used by forked workers: the server threads do not exist in the
    # child process, so a full stop() would block forever while joining
    # threads that will never run.
    def close_sockets(self):
        try:
            if self.srv is not None and self.srv.socket is not None:
                self.srv.socket.close()
        except Exception as exp:
            logger.warning('Cannot close the CherryPy backend socket : %s', exp)


    # We stop our processing, but also try to hard close our socket as cheroot is not doing it...
    def stop(self):
        # TODO: find why, but in ssl mode the stop() is locking, so bailout before
        if self.use_ssl:
            return
        try:
            self.srv.stop()
        except Exception as exp:
            logger.warning('Cannot stop the CherryPy backend : %s', exp)


    # Will run and LOCK
    def run(self):
        try:
            self.srv.start()
        except socket.error as exp:
            msg = "Error: Sorry, the port %d is not free: %s" % (self.port, exp)
            # from None stops the processing of `exp`: prevents exception in
            # exception error
            raise PortNotFree(msg) from exp
        finally:
            try:
                self.srv.stop()
            except Exception:
                pass


# WSGIRef is the default HTTP server, it CAN manage HTTPS, but at a Huge cost for the client,
# because it's only HTTP1.0
# so no Keep-Alive, and in HTTPS it's just a nightmare
class WSGIREFAdapter(bottle.ServerAdapter):

    run_callback = None

    def run(self, handler):
        daemon_thread_pool_size = self.options['daemon_thread_pool_size']
        from wsgiref.simple_server import WSGIRequestHandler
        LoggerHandler = WSGIRequestHandler
        if self.quiet:
            class QuietHandler(WSGIRequestHandler):
                def log_request(*args, **kw):
                    pass
            LoggerHandler = QuietHandler

        srv = simple_server.make_server(
            self.host,
            self.port,
            handler,
            handler_class=LoggerHandler
        )
        logger.info('Initializing a wsgiref backend with %d threads', daemon_thread_pool_size)
        use_ssl = self.options['use_ssl']
        ca_cert = self.options['ca_cert']
        ssl_cert = self.options['ssl_cert']
        ssl_key = self.options['ssl_key']

        if use_ssl:
            if not ssl:
                logger.error("Missing python ssl library,"
                             "please install it to open a https backend")
                raise Exception("Missing python ssl library, "
                                "please install it to open a https backend")
            # TLS 1.3 only (security arbitration). Also fixes the legacy
            # ssl.wrap_socket call, removed in Python 3.12.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certfile=ssl_cert, keyfile=ssl_key)
            context.minimum_version = ssl.TLSVersion.TLSv1_3
            context.maximum_version = ssl.TLSVersion.TLSv1_3
            srv.socket = context.wrap_socket(srv.socket, server_side=True)
        if WSGIREFAdapter.run_callback is not None:
            WSGIREFAdapter.run_callback(srv)
        return srv


class WSGIREFBackend(object):
    def __init__(self, host, port, use_ssl, ca_cert, ssl_key,
                 ssl_cert, hard_ssl_name_check, daemon_thread_pool_size):
        self.daemon_thread_pool_size = daemon_thread_pool_size
        self.srv = None

        try:
            def register_server(server):
                self.srv = server

            WSGIREFAdapter.run_callback = staticmethod(register_server)

            bottle.run(
                host=host,
                port=port,
                server=WSGIREFAdapter,
                quiet=True,
                use_ssl=use_ssl,
                ca_cert=ca_cert,
                ssl_key=ssl_key, ssl_cert=ssl_cert,
                daemon_thread_pool_size=daemon_thread_pool_size
            )
        except socket.error as exp:
            msg = "Error: Sorry, the port %d is not free: %s" % (port, exp)
            raise PortNotFree(msg)


    def get_sockets(self):
        if self.srv.socket:
            return [self.srv.socket]
        else:
            return []


    # Only close the listening socket, without stopping the server.
    # See CherryPyBackend.close_sockets for the rationale.
    def close_sockets(self):
        for sock in self.get_sockets():
            try:
                sock.close()
            except Exception as exp:
                logger.warning('Cannot close the WSGI backend socket : %s', exp)


    def get_socks_activity(self, socks, timeout):
        try:
            ins, _, _ = select.select(socks, [], [], timeout)
        except select.error as e:
            err = e.errno
            if err == errno.EINTR:
                return []
            elif err == errno.EBADF:
                logger.error('Failed to handle request: %s', e)
                return []
            raise
        return ins


    # We are asking us to stop, so we close our sockets
    def stop(self):
        for s in self.get_sockets():
            try:
                s.close()
            except Exception:
                pass
            self.srv.socket = None


    # Manually manage the number of threads
    def run(self):
        # Ok create the thread
        nb_threads = self.daemon_thread_pool_size
        # Keep a list of our running threads
        threads = []
        logger.info('Using a %d http pool size', nb_threads)
        while True:
            # We must not run too much threads, so we will loop until
            # we got at least one free slot available
            free_slots = 0
            while free_slots <= 0:
                to_del = [t for t in threads if not t.is_alive()]
                for t in to_del:
                    t.join()
                    threads.remove(t)
                free_slots = nb_threads - len(threads)
                if free_slots <= 0:
                    time.sleep(0.01)

            socks = self.get_sockets()
            # Blocking for 0.1 s max here
            ins = self.get_socks_activity(socks, 0.1)
            if len(ins) == 0:  # trivial case: no fd activity:
                continue
            # If we got activity, Go for a new thread!
            for sock in socks:
                if sock in ins:
                    # GO!
                    t = threading.Thread(
                        None,
                        target=self.handle_one_request_thread,
                        name='http-request',
                        args=(sock,)
                    )
                    # We don't want to hang the master thread just because this one is still alive
                    t.daemon = True
                    t.start()
                    threads.append(t)


    def handle_one_request_thread(self, sock):
        self.srv.handle_request()



def scan_executable_content(payload, _depth=0):
    """Recursively scan a deserialized put_conf payload for executable
    content (defense-in-depth for authenticated put_conf: a stolen
    inter-daemon token must not silently push code).

    Handles the real payload shapes:
    - Config-like objects (arbiter whole_conf_pack): their 'triggers'
      and 'commands' collections are scanned;
    - dict conf_packages (scheduler dispatch): values are scanned
      recursively, including the nested serialized 'conf' bytes;
    - plain Trigger/Command objects (duck-typed on my_type to avoid
      importing the objects package here);
    - Action objects (Check/EventHandler/Notification shells pushed to
      passive satellites via push_actions, audit finding G1): their
      'command' attribute is counted, and commands carrying shell
      chaining/substitution patterns (';', backticks, '$( ', '&&', '||')
      are reported as suspicious -- a forged action command is executed
      through Popen(shell=...) by the satellite worker.

    Returns {'triggers': [trigger names with code_src],
             'commands': <number of commands with command_line>,
             'actions': <number of action objects with a command>,
             'suspicious_actions': [<sample of chaining commands>],
             'modules': <number of Module conf objects>,
             'suspicious_modules': [<module samples with invalid type or
                                     sensitive attributes>]}
    Command, Action and Module objects are counted but never refused:
    every legitimate configuration and dispatch carries them.
    """
    result = {'triggers': [], 'commands': 0, 'actions': 0,
              'suspicious_actions': [], 'modules': 0,
              'suspicious_modules': []}
    if _depth > 6:
        return result

    def merge(sub):
        result['triggers'].extend(sub['triggers'])
        result['commands'] += sub['commands']
        result['actions'] += sub['actions']
        result['suspicious_actions'].extend(sub['suspicious_actions'])
        result['modules'] += sub['modules']
        result['suspicious_modules'].extend(sub['suspicious_modules'])

    # Nested serialized configuration (scheduler conf_package 'conf'
    # value is serialize(Config) bytes): deserialize with the full
    # whitelist -- this runs only on authenticated put_conf endpoints.
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = deserialize(payload)
        except Exception as exp:
            logger.debug('put_conf scan: cannot deserialize nested payload: %s', exp)
            return result
        merge(scan_executable_content(payload, _depth + 1))
        return result
    if isinstance(payload, dict):
        for value in payload.values():
            merge(scan_executable_content(value, _depth + 1))
        return result
    if isinstance(payload, (list, tuple, set, frozenset)):
        for item in payload:
            merge(scan_executable_content(item, _depth + 1))
        return result
    if payload is None or isinstance(payload, (str, int, float, bool)):
        return result

    my_type = getattr(payload, 'my_type', None)
    if my_type == 'trigger':
        code_src = getattr(payload, 'code_src', '') or ''
        # compile() accepts str AND bytes (objects/trigger.py compiles
        # code_src directly: code_bin = compile(code_src, ...)): a bytes
        # code_src carries executable content too and must not bypass
        # this scan (audit finding F1). bytearray is accepted as well.
        if isinstance(code_src, (str, bytes, bytearray)) and code_src.strip():
            result['triggers'].append(
                str(getattr(payload, 'trigger_name', None)
                    or getattr(payload, 'get_name', lambda: '?')()))
        return result
    if my_type == 'command':
        if getattr(payload, 'command_line', ''):
            result['commands'] += 1
        return result
    if my_type in ('check', 'eventhandler', 'notification'):
        # Action shells pushed to passive satellites (audit G1): the
        # 'command' attribute is executed through Popen(shell=...) by
        # the satellite worker. Count every action, and report the ones
        # whose command carries shell chaining / substitution patterns
        # (';', backticks, '$(', '&&', '||') -- a legitimate plugin
        # invocation does not chain commands, a forged one does.
        command = getattr(payload, 'command', '') or ''
        if isinstance(command, (str, bytes, bytearray)) and command.strip():
            result['actions'] += 1
            if isinstance(command, (bytes, bytearray)):
                command = bytes(command).decode('utf-8', 'replace')
            if any(pattern in command
                   for pattern in (';', '`', '$(', '&&', '||')):
                result['suspicious_actions'].append(command[:120])
        return result
    if my_type == 'module':
        # Audit G10: Module conf objects are passed to real module
        # constructors (modulesmanager.get_instances ->
        # module.get_instance(mod_conf)) whose attributes drive file
        # paths and sockets. Validate the module_type format and report
        # sensitive attributes (database_file, socket, host) so pushed
        # module configurations are audit-logged. Never refused here:
        # legitimate dispatches carry Module confs.
        module_type = str(getattr(payload, 'module_type', '') or '')
        name = str(getattr(payload, 'module_name', None)
                   or getattr(payload, 'get_name', lambda: '?')())
        result['modules'] += 1
        sensitive = []
        for attr in ('database_file', 'socket', 'host'):
            value = getattr(payload, attr, None)
            if value:
                sensitive.append('%s=%r' % (attr, str(value)[:80]))
        if sensitive or not re.match(r'^[A-Za-z0-9_-]+$', module_type):
            result['suspicious_modules'].append(
                '%s(type=%r%s)' % (name, module_type,
                                   (', ' + ', '.join(sensitive)) if sensitive else ''))
        return result

    # Config-like containers: scan their triggers/commands collections.
    for coll_name in ('triggers', 'commands'):
        coll = getattr(payload, coll_name, None)
        if coll is None:
            continue
        try:
            iterator = iter(coll)
        except TypeError:
            continue
        for item in iterator:
            merge(scan_executable_content(item, _depth + 1))
    return result


class HTTPDaemon(object):

    # Endpoints exempt from authentication: liveness only, they carry no
    # sensitive data and are needed for connection diagnostics.
    # Everything else requires a valid X-Shinken-Token header.
    AUTH_EXEMPT_ENDPOINTS = frozenset(['ping', 'get_running_id'])

    # PUT endpoints whose authenticated payload is scanned for executable
    # content before the callback runs (audit G1: push_actions carries
    # Action shells whose 'command' is executed through Popen by the
    # satellite worker -- it must be audited like put_conf).
    SCANNED_PUT_ENDPOINTS = frozenset(['put_conf', 'push_actions'])

    def __init__(self, host, port, http_backend, use_ssl, ca_cert,
                 ssl_key, ssl_cert, hard_ssl_name_check,
                 daemon_thread_pool_size, auth_token='',
                 allow_unauthenticated=False,
                 put_conf_refuse_code_triggers=False):
        self.port = port
        self.host = host
        self.srv = None
        # Defense-in-depth for authenticated put_conf (stolen-token
        # hardening, audit finding "shinken-http-unauth-put-conf-rce"
        # residual): when True, a put_conf whose payload carries Trigger
        # objects with a non-empty code_src is refused (403) before the
        # callback. Command objects are never refused (every legitimate
        # configuration carries check commands). See
        # _scan_put_conf_payload.
        self.put_conf_refuse_code_triggers = put_conf_refuse_code_triggers
        # Port = 0 means "I don't want HTTP server"
        if self.port == 0:
            return

        self.use_ssl = use_ssl
        self.auth_token = auth_token
        self.allow_unauthenticated = allow_unauthenticated
        if not self.auth_token and not self.allow_unauthenticated:
            logger.critical(
                "HTTP authentication is NOT configured (no shared secret "
                "token). Fail-closed mode: only %s answer, all other "
                "endpoints return 401. Create %s (see "
                "packaging/gen-shared-secret.sh) and restart all daemons, "
                "or set http_allow_unauthenticated=1 temporarily for "
                "migrations." % (', '.join(sorted(self.AUTH_EXEMPT_ENDPOINTS)),
                                 sharedsecret.DEFAULT_SHARED_SECRET_FILE))

        self.registered_fun = {}
        self.registered_fun_names = []
        self.registered_fun_defaults = {}

        protocol = 'http'
        if use_ssl:
            protocol = 'https'
        self.uri = '%s://%s:%s' % (protocol, self.host, self.port)
        logger.info("Opening HTTP socket at %s", self.uri)

        if http_backend == 'cherrypy' or http_backend == 'auto' and CherryPyWSGIServer:
            self.srv = CherryPyBackend(
                host,
                port,
                use_ssl,
                ca_cert,
                ssl_key,
                ssl_cert,
                hard_ssl_name_check,
                daemon_thread_pool_size
            )
        else:
            logger.warning('Loading the old WSGI Backend. cheroot is recommended instead')
            self.srv = WSGIREFBackend(
                host,
                port,
                use_ssl,
                ca_cert,
                ssl_key,
                ssl_cert,
                hard_ssl_name_check,
                daemon_thread_pool_size
            )

        self.lock = threading.RLock()


    # Get the server socket but not if disabled or closed
    def get_sockets(self):
        if self.port == 0 or self.srv is None:
            return []
        return self.srv.get_sockets()


    def run(self):
        self.srv.run()


    def _check_request_token(self, cbname):
        """Authenticate the current HTTP request before anything else.

        Returns True when the request carries a valid token (or is on an
        exempt endpoint), False when it is unauthenticated but allowed
        through the migration escape hatch. Aborts with 401 when the
        request must be refused.

        Decisions applied here:
        (a) fail-closed: a server without a configured token only answers
            the exempt endpoints, everything else gets a 401;
        (b) http_allow_unauthenticated=1 lets unauthenticated requests
            through, logged CRITICAL at each use;
        (c) everything is protected except ping and get_running_id.
        """
        if cbname in self.AUTH_EXEMPT_ENDPOINTS:
            return True
        token = bottle.request.get_header(sharedsecret.HEADER_NAME)
        if self.auth_token:
            if token and hmac.compare_digest(token, self.auth_token):
                return True
        if self.allow_unauthenticated:
            logger.critical(
                "HTTP: unauthenticated request on /%s allowed through "
                "http_allow_unauthenticated=1 (MIGRATION ESCAPE HATCH - "
                "INSECURE, disable it once the upgrade is done)", cbname)
            return False
        abort(401, 'Authentication required: missing or invalid %s header'
                   % sharedsecret.HEADER_NAME)

    def _parse_request_params(self, cbname, method, request, args=[],
                              allow_code_classes=False):
        """
        Parses the incoming request, and process the callback parametrs

        :param list args: The callback parameters
        :param bool allow_code_classes: when True, the PUT body is
        deserialized with the full PICKLE_SAFE whitelist (code-bearing
        classes like Trigger/Command allowed). Must only be True for
        authenticated put_conf endpoints.
        :rtype: mixed
        :return: The callback parameters
        """
        if method in ('get', 'post'):
            parms = {}
            for arg in args:
                val = None
                if method == 'post':
                    val = request.forms.get(arg, None)
                elif method == 'get':
                    val = request.GET.get(arg, None)
                if val:
                    parms[arg] = val
                else:
                    # Checks if the missing arg has a default value
                    default_args = self.registered_fun_defaults.get(cbname, {})
                    if arg not in default_args:
                        abort(400, 'Missing argument %s' % arg)
            return parms
        elif method == 'put':
            content = request.body
            # PICKLE_SAFE conditioned on authentication (decision d):
            # reduced class set (no Trigger/Command) by default; the full
            # whitelist only for put_conf endpoints whose token was
            # validated (allow_code_classes).
            if allow_code_classes:
                return deserialize(content)
            return deserialize(content,
                               allowed_classes=PICKLE_SAFE_REDUCED)
        else:
            abort(400, 'Unmanaged HTTP method: %s' % method)

    def _scan_put_conf_payload(self, cbname, params):
        """Defense-in-depth scan of an AUTHENTICATED PUT payload
        (stolen-token hardening, residual of the
        "shinken-http-unauth-put-conf-rce" finding, extended to pushed
        actions -- audit finding G1).

        - Always logs a WARNING when the received payload carries
          executable content (Trigger code_src, Command command_line,
          Action commands with shell chaining patterns, or Module confs
          with sensitive attributes / invalid module_type), with the
          client address: detection capability for a stolen token
          pushing code. Legitimate action dispatches (plugin
          invocations without chaining) are counted but NOT logged, to
          avoid flooding the logs on every passive-satellite push.
        - When put_conf_refuse_code_triggers is enabled (opt-in, ini
          property), a payload carrying Trigger objects with a
          non-empty code_src is REFUSED (403) before the callback.
          Command and Action objects are never refused: every
          legitimate configuration and dispatch carries commands, so
          refusing them would break the arbiter -> satellite dispatch.
        """
        findings = scan_executable_content(params)
        if findings['triggers'] or findings['commands'] \
                or findings['suspicious_actions'] \
                or findings['suspicious_modules']:
            logger.warning(
                "HTTP: /%s received a payload with executable content "
                "from %s: %d trigger(s) with code_src [%s], %d command(s) "
                "with command_line, %d action(s) with command (%d "
                "suspicious: %s), %d module conf(s) (%d with sensitive "
                "attributes or invalid type: %s). If this dispatch is "
                "unexpected, the inter-daemon token may be compromised.",
                cbname, bottle.request.remote_addr,
                len(findings['triggers']),
                ', '.join(findings['triggers'][:10]) or '-',
                findings['commands'],
                findings['actions'],
                len(findings['suspicious_actions']),
                '; '.join(findings['suspicious_actions'][:5]) or '-',
                findings['modules'],
                len(findings['suspicious_modules']),
                '; '.join(findings['suspicious_modules'][:5]) or '-')
        if findings['triggers'] and self.put_conf_refuse_code_triggers:
            logger.critical(
                "HTTP: /%s REFUSED from %s: configuration carries Trigger "
                "code_src (%s) and put_conf_refuse_code_triggers=1",
                cbname, bottle.request.remote_addr,
                ', '.join(findings['triggers'][:10]))
            abort(403, 'put_conf refused: configuration contains Trigger '
                       'code_src (put_conf_refuse_code_triggers=1)')


    def register(self, obj):
        methods = inspect.getmembers(obj, predicate=inspect.ismethod)
        merge = [
            cbname for (cbname, callback) in methods
            if cbname in self.registered_fun_names
        ]
        if merge != []:
            methods_in = [
                m.__name__ for m in list(obj.__class__.__dict__.values())
                if inspect.isfunction(m)
            ]
            methods = [m for m in methods if m[0] in methods_in]
        for (cbname, callback) in methods:
            if cbname.startswith('_'):
                continue
            # Get the args of the function to catch them in the queries
            argspec = inspect.getfullargspec(callback)
            keywords = argspec.varkw
            args = argspec.args
            varargs = argspec.varargs
            defaults = argspec.defaults
            # If we got some defauts, save arg=value so we can lookup
            # for them after
            if defaults:
                default_args = list(zip(
                    argspec.args[-len(argspec.defaults):],
                    argspec.defaults
                ))
                _d = {}
                for (argname, defavalue) in default_args:
                    _d[argname] = defavalue
                self.registered_fun_defaults[cbname] = _d
            # remove useless self in args, because we alredy got a bonded method callback
            if 'self' in args:
                args.remove('self')
            #print("Registering", cbname, args, obj)
            self.registered_fun_names.append(cbname)
            self.registered_fun[cbname] = (callback)

            # WARNING : we MUST do a 2 levels function here, or the f_wrapper
            # will be uniq and so will link to the last function again
            # and again
            def register_callback(cbname, args, callback, obj, lock):
                def f_wrapper():
                    try:
                        t0 = time.time()
                        args_time = aqu_lock_time = calling_time = json_time = 0
                        need_lock = getattr(callback, 'need_lock', True)

                        # Authenticate BEFORE parsing parameters or calling
                        # anything: an unauthenticated request never reaches
                        # the callback. Returns True when a valid token was
                        # presented (used for the conditioned PICKLE_SAFE).
                        token_ok = self._check_request_token(cbname)

                        # Warning : put the bottle.response set inside the wrapper
                        # because outside it will break bottle
                        method = getattr(callback, 'method', 'get').lower()
                        params = self._parse_request_params(
                            cbname,
                            method,
                            bottle.request,
                            args,
                            # PICKLE_SAFE conditioned on authn (decision d):
                            # the full whitelist (code-bearing classes) is
                            # only for put_conf endpoints whose token was
                            # actually validated.
                            allow_code_classes=(token_ok and cbname == 'put_conf')
                        )

                        # Defense-in-depth on authenticated PUT endpoints carrying
                        # executable content (put_conf, push_actions -- audit G1):
                        # scan the deserialized payload BEFORE the callback runs.
                        if cbname in self.SCANNED_PUT_ENDPOINTS and token_ok \
                                and method == 'put':
                            self._scan_put_conf_payload(cbname, params)

                        t1 = time.time()
                        args_time = t1 - t0

                        if need_lock:
                            logger.debug("HTTP: calling lock for %s", cbname)
                            lock.acquire()

                        t2 = time.time()
                        aqu_lock_time = t2 - t1

                        try:
                            if method in ('get', 'post'):
                                cbres = callback(**params)
                            else:
                                cbres = callback(params)
                        # Always call the lock release if need
                        finally:
                            # Ok now we can release the lock
                            if need_lock:
                                lock.release()

                        t3 = time.time()
                        calling_time = t3 - t2

                        global_time = t3 - t0
                        logger.debug(
                            "Debug perf: %s [args:%s] [aqu_lock:%s] "
                            "[calling:%s] [global:%s]",
                            cbname,
                            args_time,
                            aqu_lock_time,
                            calling_time,
                            global_time
                        )
                        lst = [
                            ('args', args_time),
                            ('aqulock', aqu_lock_time),
                            ('calling', calling_time),
                            ('global', global_time)
                        ]
                        # increase the stats timers
                        for (k, _t) in lst:
                            statsmgr.timing('http.%s.%s' % (cbname, k), _t, 'perf')

                        return cbres
                    except bottle.HTTPError:
                        # Let bottle HTTP errors (400, 403, ...) reach the
                        # client as-is instead of converting them to 500.
                        raise
                    except Exception as e:
                        logger.error("HTTP Request error: %s", e)
                        logger.error("function: %s", cbname)
                        logger.error("object: %s", obj)
                        logger.error(traceback.format_exc())
                        # Do not send the exception details to the client:
                        # they can leak internal paths, class names or
                        # memory addresses. Full details stay in the logs.
                        abort(500, "Internal Server Error. Please check server logs for more details")

                # Ok now really put the route in place
                bottle.route('/' + cbname, callback=f_wrapper,
                             method=getattr(callback, 'method', 'get').upper())
                # and the name with - instead of _ if need
                cbname_dash = cbname.replace('_', '-')
                if cbname_dash != cbname:
                    bottle.route('/' + cbname_dash, callback=f_wrapper,
                                 method=getattr(callback, 'method', 'get').upper())


            register_callback(cbname, args, callback, obj, self.lock)

        # Add a simple / page
        def slash():
            return "OK"
        bottle.route('/', callback=slash)


    def unregister(self, obj):
        return


    def handleRequests(self, s):
        self.srv.handle_request()


    # Close all sockets and delete the server object to be sure
    # no one is still alive
    def shutdown(self):
        if self.srv is not None:
            self.srv.stop()
            self.srv = None


    # Only close the listening sockets, without stopping the server.
    # To be used in forked child processes (workers): the server
    # threads do not exist there, so shutdown() would block forever.
    def close_sockets(self):
        if self.srv is not None:
            self.srv.close_sockets()
            self.srv = None


    def get_socks_activity(self, timeout):
        try:
            ins, _, _ = select.select(self.get_sockets(), [], [], timeout)
        except select.error as e:
            errnum, _ = e
            if errnum == errno.EINTR:
                return []
            raise
        return ins


# TODO: clean this hack:
# see usage within basemodule & http_daemon.
daemon_inst = None
