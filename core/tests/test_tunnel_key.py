"""The tunnel server key: worked out in Python, so the web side has it even before the tunnel manager wrote server.pub."""
import base64
import os
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from core import tunnel


class TunnelKeyTests(SimpleTestCase):
    # RFC 7748 6.1 (Alice): the private key and the public key WireGuard derives from it
    PRIV = base64.b64encode(bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")).decode()
    PUB = base64.b64encode(bytes.fromhex("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")).decode()

    def test_public_from_private(self):
        self.assertEqual(tunnel.public_from_private(self.PRIV), self.PUB)
        self.assertEqual(tunnel.public_from_private("nonsense"), "")

    def test_web_side_works_it_out_without_server_pub(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(tunnel, "WG_PUBLIC_FILE", Path(d) / "server.pub"), \
                mock.patch.object(tunnel, "WG_PRIVATE_FILE", Path(d) / "server.key"), \
                mock.patch.dict(os.environ, {"TAPTAP_WG_PUBLIC_KEY": "", "TAPTAP_WG_PRIVATE_KEY": ""}):
            self.assertEqual(tunnel.server_public_key(), "")
            (Path(d) / "server.key").write_text(self.PRIV + "\n")
            self.assertEqual(tunnel.server_public_key(), self.PUB)

    def test_manager_makes_a_key_even_without_wireguard_tools(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(tunnel, "WG_KEY_DIR", Path(d)), \
                mock.patch.object(tunnel, "WG_PUBLIC_FILE", Path(d) / "server.pub"), \
                mock.patch.object(tunnel, "WG_PRIVATE_FILE", Path(d) / "server.key"), \
                mock.patch.object(tunnel, "_run", side_effect=FileNotFoundError("wg")), \
                mock.patch.dict(os.environ, {"TAPTAP_WG_PRIVATE_KEY": ""}):
            _, pub = tunnel.ensure_server_identity()
            self.assertEqual((Path(d) / "server.pub").read_text().strip(), pub)
            self.assertEqual(tunnel.public_from_private((Path(d) / "server.key").read_text()), pub)
