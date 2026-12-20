#!/usr/bin/env python3
"""Send a raw LQL query to a livestatus backend and print the response.

Usage:
    printf 'GET hosts\\nColumns: name\\n\\n' | python3 lql.py [port]

The query is read from stdin (raw bytes, so \\n works naturally), sent to
127.0.0.1:<port> (default 50000), and the full response is written to
stdout. Exit code is 0 if the backend answered, 1 on connection error.
"""
import socket
import sys


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 50000
    host = sys.argv[2] if len(sys.argv) > 2 else '127.0.0.1'
    req = sys.stdin.buffer.read()
    try:
        s = socket.create_connection((host, port), timeout=5)
    except OSError as err:
        print('lql: cannot connect to %s:%d: %s' % (host, port, err), file=sys.stderr)
        return 1
    s.sendall(req)
    s.shutdown(socket.SHUT_WR)
    out = b''
    while True:
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        out += chunk
    s.close()
    sys.stdout.buffer.write(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
