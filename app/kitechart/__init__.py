"""Kite 2×2 Charts: the Python side. Started by app/kitedesktop.py."""

from .tls import use_system_certificates

use_system_certificates()   # before any HTTPS request (see tls.py)
