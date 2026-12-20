#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""TLS hardening regression tests (security arbitration):

- inter-daemon HTTPS is TLS 1.3 only: a TLS 1.3 handshake succeeds
  against the real Shinken HTTP daemon (cheroot backend), a TLS 1.2
  client is refused;
- client certificate verification is ON by default: a self-signed
  server certificate unknown to the system CA bundle is rejected,
  unless the CA file is provided (ca_cert) or verification is
  explicitly disabled (verify_ssl=False, the tls_verify=0 migration
  escape hatch);
- packaging/gen-certs.sh generates strong-algorithm certificates:
  EC (secp384r1) by default, RSA 3072 on request, ML-DSA-65 when
  explicitly requested and supported by the local OpenSSL.

Run like the other tests: cd test && python test_tls_hardening.py
"""

import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bottle

from shinken.http_daemon import HTTPDaemon
from shinken.http_client import HTTPClient, HTTPException

TOKEN = 'tls-hardening-test-token-0123456789abcdef'
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN_CERTS = os.path.join(REPO_ROOT, 'packaging', 'gen-certs.sh')


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def generate_certs(dest_dir, algo='auto', extra_env=None):
    """Run packaging/gen-certs.sh with CERTS_DIR redirected to dest_dir."""
    os.makedirs(dest_dir, exist_ok=True)
    script = os.path.join(dest_dir, 'gen-certs.sh')
    with open(GEN_CERTS) as f:
        content = f.read()
    content = content.replace('CERTS_DIR=/etc/shinken/certs',
                              'CERTS_DIR=%s' % dest_dir, 1)
    with open(script, 'w') as f:
        f.write(content)
    env = dict(os.environ)
    env['GEN_CERTS_ALGO'] = algo
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(['sh', script], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=120)
    return proc


def cert_public_key_algo(cert_path):
    out = subprocess.run(['openssl', 'x509', '-in', cert_path, '-noout', '-text'],
                         stdout=subprocess.PIPE, timeout=30).stdout.decode()
    for line in out.splitlines():
        line = line.strip()
        if line.startswith('Public Key Algorithm:'):
            return line.split(':', 1)[1].strip()
    return ''


def openssl_supports_mldsa():
    out = subprocess.run(['openssl', 'list', '-signature-algorithms'],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=30).stdout.decode()
    return 'ML-DSA-65' in out


class DummyInterface(object):
    def ping(self):
        return 'pong'


class TestTLSHardening(unittest.TestCase):
    """Real handshakes against the real Shinken HTTP daemon (cheroot)."""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix='shinken-tls-test-')
        cls.certs = os.path.join(cls.tmpdir, 'certs')
        proc = generate_certs(cls.certs, algo='auto')
        if proc.returncode != 0 or not os.path.exists(
                os.path.join(cls.certs, 'server.cert')):
            raise RuntimeError('gen-certs.sh failed: %s'
                               % proc.stderr.decode()[-500:])
        cls.ca_pem = os.path.join(cls.certs, 'ca.pem')
        cls.server_cert = os.path.join(cls.certs, 'server.cert')
        cls.server_key = os.path.join(cls.certs, 'server.key')

        cls.port = free_port()
        bottle.default_app.push(bottle.Bottle())
        cls.interface = DummyInterface()
        cls.server = HTTPDaemon('127.0.0.1', cls.port, 'cherrypy', True,
                                cls.ca_pem, cls.server_key, cls.server_cert,
                                False, 4, auth_token=TOKEN)
        cls.server.register(cls.interface)
        cls.server_thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.server_thread.start()
        # Wait for the TCP port to accept connections.
        for _ in range(100):
            try:
                s = socket.create_connection(('127.0.0.1', cls.port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError('TLS test server did not start on port %d'
                               % cls.port)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
        except Exception:
            pass
        bottle.default_app.pop()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def client(self, **kwargs):
        kwargs.setdefault('address', '127.0.0.1')
        kwargs.setdefault('port', self.port)
        kwargs.setdefault('use_ssl', True)
        kwargs.setdefault('timeout', 5)
        kwargs.setdefault('data_timeout', 5)
        kwargs.setdefault('token', TOKEN)
        return HTTPClient(**kwargs)

    def test_tls13_handshake_succeeds_with_ca(self):
        """TLS 1.3 handshake OK through the real daemon + Shinken client."""
        c = self.client(ca_cert=self.ca_pem)
        self.assertEqual(b'pong', c.get('ping'))

    def test_tls13_is_the_negotiated_version(self):
        """Raw client: the server negotiates TLSv1.3."""
        ctx = ssl.create_default_context(cafile=self.ca_pem)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            with ctx.wrap_socket(sock, server_hostname='localhost') as ssock:
                self.assertEqual('TLSv1.3', ssock.version())

    def test_tls12_client_is_refused(self):
        """A TLS 1.2-only client must be refused by the server."""
        ctx = ssl.create_default_context(cafile=self.ca_pem)
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        with self.assertRaises(ssl.SSLError):
            with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
                with ctx.wrap_socket(sock, server_hostname='localhost'):
                    pass

    def test_default_verification_rejects_unknown_self_signed_ca(self):
        """Default client (system CA bundle only) rejects our self-signed CA."""
        c = self.client()  # no ca_cert: system bundle only
        with self.assertRaises(HTTPException):
            c.get('ping')

    def test_opt_out_verify_false_is_an_explicit_escape_hatch(self):
        """verify_ssl=False (tls_verify=0) connects despite the unknown CA."""
        c = self.client(verify_ssl=False)
        self.assertEqual(b'pong', c.get('ping'))
        self.assertFalse(c.session.verify)

    def test_default_client_verifies(self):
        """The default client has verification enabled."""
        c = self.client(ca_cert=self.ca_pem)
        self.assertEqual(self.ca_pem, c.session.verify)


class TestGenCertsAlgorithms(unittest.TestCase):
    """packaging/gen-certs.sh algorithm selection and fallbacks."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='shinken-gencerts-test-')

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def gen(self, algo, extra_env=None):
        dest = os.path.join(self.tmpdir, 'certs-%s' % algo)
        proc = generate_certs(dest, algo=algo, extra_env=extra_env)
        self.assertEqual(0, proc.returncode,
                         'gen-certs.sh failed: %s' % proc.stderr.decode()[-300:])
        cert = os.path.join(dest, 'server.cert')
        # gen-certs.sh exits 0 by design even when generation failed
        # (install must not fail): always check the certificate exists and
        # show the script stderr + produced files otherwise, so a CI
        # failure carries the root cause instead of a cryptic empty algo.
        self.assertTrue(
            os.path.exists(cert),
            'gen-certs.sh exited 0 but generated no server.cert; '
            'stderr: %s; files in %s: %s'
            % (proc.stderr.decode()[-500:], dest, sorted(os.listdir(dest))))
        return cert

    def test_auto_generates_ec_certificate(self):
        cert = self.gen('auto')
        algo = cert_public_key_algo(cert)
        self.assertIn('ecPublicKey', algo,
                      'auto default must be a strong elliptic curve, got %r' % algo)

    def test_rsa_generates_rsa_certificate(self):
        cert = self.gen('rsa')
        algo = cert_public_key_algo(cert)
        self.assertIn('rsaEncryption', algo)

    def test_unknown_algo_falls_back_to_auto(self):
        cert = self.gen('foobar')
        algo = cert_public_key_algo(cert)
        self.assertIn('ecPublicKey', algo)

    def test_pqc_when_supported_otherwise_ec_fallback(self):
        cert = self.gen('pqc')
        algo = cert_public_key_algo(cert)
        if openssl_supports_mldsa():
            self.assertIn('ML-DSA', algo,
                          'pqc requested on a supporting OpenSSL must give ML-DSA')
        else:
            self.assertIn('ecPublicKey', algo,
                          'pqc on an unsupported OpenSSL must fall back to EC')

    def test_existing_certificates_are_never_overwritten(self):
        cert = self.gen('auto')
        with open(cert, 'rb') as f:
            before = f.read()
        # Second run: everything already present -> no-op, files untouched.
        proc = generate_certs(os.path.dirname(cert), algo='rsa')
        self.assertEqual(0, proc.returncode)
        with open(cert, 'rb') as f:
            self.assertEqual(before, f.read())

    def test_long_fqdn_still_generates_a_certificate(self):
        """Regression test: a FQDN longer than 64 characters must not
        silently abort certificate generation.

        The X.509 commonName is limited to 64 characters (ub-common-name).
        gen-certs.sh used to put the raw `hostname -f` FQDN in the CSR
        subject ("-subj /CN=$HOSTNAME"): on hosts with a long FQDN (cloud
        CI runners) openssl req failed with "string too long: maxsize=64",
        the rsa:3072 fallback failed identically (same -subj) and the
        script exited 0 by design, leaving NO server certificate -- which
        made TestGenCertsAlgorithms fail with a cryptic empty algorithm
        on GitHub Actions runners. The script now falls back to the short
        hostname (kernel HOST_NAME_MAX = 64) for the certificate CN/SAN.
        """
        fakebin = os.path.join(self.tmpdir, 'fakebin')
        os.makedirs(fakebin)
        long_fqdn = ('runnervm-abcdef0123456789abcdef0123456789'
                     'abcdef0123456789.internal.cloudapp.net')
        self.assertGreater(len(long_fqdn), 64)
        fake_hostname = os.path.join(fakebin, 'hostname')
        with open(fake_hostname, 'w') as f:
            f.write('#!/bin/sh\n'
                    'if [ "$1" = "-f" ]; then\n'
                    '    echo "%s"\n'
                    'else\n'
                    '    echo "runnervm"\n'
                    'fi\n' % long_fqdn)
        os.chmod(fake_hostname, 0o755)
        env = {'PATH': fakebin + os.pathsep + os.environ.get('PATH', '')}
        cert = self.gen('auto', extra_env=env)
        algo = cert_public_key_algo(cert)
        self.assertIn('ecPublicKey', algo)
        # The certificate subject CN must respect the 64-character limit.
        # RFC2253 nameopt gives a stable "subject=CN=<value>" format on
        # every OpenSSL version (the oneline format inserts spaces around
        # '=' on OpenSSL 3.0).
        out = subprocess.run(['openssl', 'x509', '-in', cert, '-noout',
                              '-subject', '-nameopt', 'RFC2253'],
                             stdout=subprocess.PIPE, timeout=30).stdout.decode()
        cn = [l for l in out.splitlines() if l.startswith('subject=')]
        self.assertTrue(cn, 'no subject found in %r' % out)
        value = cn[0].split('CN=', 1)[1].strip()
        self.assertLessEqual(len(value), 64)


if __name__ == '__main__':
    unittest.main()
