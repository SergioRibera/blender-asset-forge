"""Run with python3 -m unittest discover -s tests. No network or Blender required."""
import hashlib
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import forge


class HorrdTests(unittest.TestCase):
    def setUp(self):
        self.uid = "sample-cc0"
        self.data = b"glTF sample"
        self.file = {"url": f"https://horrd.com/assets/files/{self.uid}-model.glb",
                     "bytes": len(self.data), "sha256": hashlib.sha256(self.data).hexdigest()}
        self.model = {"id": self.uid, "title": "Sample", "kind": "Model", "provider": "horrd",
                      "page": f"https://horrd.com/asset/{self.uid}", "license": "CC0-1.0",
                      "files": {"GLB": self.file}}

    def test_all_skips_horrd(self):
        providers = {name: Mock(return_value=[]) for name in forge.SEARCH}
        with patch.dict(forge.SEARCH, providers), patch.object(forge, "load_env_file"), \
                patch.object(forge, "sketchfab_search", return_value=[]), redirect_stdout(io.StringIO()):
            self.assertEqual(forge.main(["search", "all", "sample"]), 0)
            providers["horrd"].assert_not_called()

    def test_search(self):
        hit = dict(self.model, files=["GLB"])
        rows = [dict(hit, provider="other"), dict(hit, license="CC-BY"), hit]
        with patch.object(forge, "http_json", return_value={"items": rows}) as request:
            search = forge.SEARCH["horrd"]
            self.assertEqual(search("A & B", "hdris", 3), [])
            request.assert_not_called()
            results = search("A & B", "models", 3)
            self.assertEqual([m["id"] for m in results], [self.uid])
            self.assertIn("q=A+%26+B", request.call_args.args[0])

    def test_rejects_invalid_id_license_and_file_origin(self):
        with patch.object(forge, "http_json") as lookup, patch.object(forge, "download") as download:
            fetch = forge.FETCH["horrd"]
            self.assertRaises(forge.ForgeError, fetch, "../bad", "1k", None)
            lookup.assert_not_called()
            for row in [dict(self.model, license="CC-BY"), dict(self.model, id="other"),
                        dict(self.model, files={"GLB": dict(self.file, url="https://example.org")})]:
                lookup.return_value = row
                self.assertRaises(forge.ForgeError, fetch, self.uid, "1k", None)
            download.assert_not_called()

    def test_cache_credit_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(forge, "cache_root", return_value=Path(tmp)), \
                patch.object(forge, "http_json", return_value=self.model), \
                patch.object(forge.urllib.request, "urlopen", return_value=io.BytesIO(self.data)) as get:
            result = forge.horrd_fetch(self.uid, "1k", None)
            path = Path(result["main"])
            self.assertEqual(path.read_bytes(), self.data)
            self.assertEqual(forge.credits()["credits"][0]["url"], self.model["page"])
            forge.horrd_fetch(self.uid, "1k", None)
            path.write_bytes(b"X" * len(self.data))
            self.assertRaises(forge.ForgeError, forge.horrd_fetch, self.uid, "1k", None)
            self.assertFalse(path.exists())
            get.assert_called_once()
