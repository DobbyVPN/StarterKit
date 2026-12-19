"""Offline regression for the gateway's actual script entry point."""

import os
import runpy
import socketserver
import unittest
from pathlib import Path
from unittest.mock import patch


class GuardStartup(unittest.TestCase):
    def test_https_client_remains_available_after_startup(self):
        script = Path(__file__).parent / "runtime" / "guard.py"
        with (
            patch.dict(os.environ, MODE="simulation"),
            patch("os.umask"),
            patch.object(Path, "unlink"),
            patch.object(socketserver.UnixStreamServer, "__init__", return_value=None),
            patch.object(socketserver.UnixStreamServer, "serve_forever"),
            patch("threading.Thread.start"),
        ):
            gateway = runpy.run_path(str(script), run_name="__main__")
        # Construct the client without connecting or reading any credentials.
        client = gateway["http"].client.HTTPSConnection("example.invalid", timeout=1)
        self.assertIsNone(client.sock)
        client.close()


if __name__ == "__main__":
    unittest.main()
