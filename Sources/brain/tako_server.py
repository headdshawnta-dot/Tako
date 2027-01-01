#!/usr/bin/env python3
"""Hanako's brain takes this seat. Upstream Tako's own server is tako_server_upstream.py.

The native app starts this file as `tako_server.py --with-app`; it only reads one
stdout line (http://127.0.0.1:<port>/?t=<token>) and talks HTTP from there.
"""
import sys

import hana_server

if __name__ == "__main__":
    raise SystemExit(hana_server.main())
