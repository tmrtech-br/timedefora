"""Isolated API stand-in: no database, HTTP traffic, or production ports."""
import socket
import sys
import time

port, mode, lifetime = int(sys.argv[1]), sys.argv[2], float(sys.argv[3])
assert port != 8000
if mode == 'bind':
    listener = socket.socket()
    try:
        listener.bind(('127.0.0.1', port))
        listener.listen()
    except OSError:
        sys.exit(3)
time.sleep(lifetime)
sys.exit(3 if mode == 'startupfail' else (7 if mode == 'fail' else 0))
