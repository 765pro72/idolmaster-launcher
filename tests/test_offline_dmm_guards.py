"""Self-contained regression tests for offline System/Check and Firebase guards."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MITM_DIR = ROOT / 'mitm'


def _load_module(name, path, argv=None):
    saved_argv = sys.argv[:]
    saved_path = sys.path[:]
    try:
        if argv is not None:
            sys.argv = argv
        if str(MITM_DIR) not in sys.path:
            sys.path.insert(0, str(MITM_DIR))
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = saved_argv
        sys.path = saved_path


class OfflineDmmGuardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix='gkm-dmm-guards-')
        cls._saved_env = {k: os.environ.get(k) for k in ('GKM_SECKEY', 'GKM_AESKEY')}
        os.environ.setdefault('GKM_SECKEY', '00' * 16)
        os.environ.setdefault('GKM_AESKEY', '11' * 32)
        cls.unlock = _load_module('test_unlock_mod', MITM_DIR / 'unlock.py')
        cls.cache_server = _load_module('test_cache_server_mod', MITM_DIR / 'cache_server.py')
        cls.offline_proxy = _load_module(
            'test_offline_proxy_mod',
            MITM_DIR / 'offline_proxy.py',
            argv=[str(MITM_DIR / 'offline_proxy.py'), 'replay', cls._tmpdir.name],
        )

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls._tmpdir.cleanup()

    def test_ensure_offline_system_check_heals_missing_f11_and_blank_f10(self):
        u = self.unlock
        broken_pt = (
            u._ld(3, b'Prd')
            + u._ld(10, b'')
            + u._ld(10, b'')
            + u._ld(10, b'dmmgames_coin_0001')
        )
        broken_rb = u.encrypt_body(broken_pt)

        healed_rb = self.cache_server.ensure_offline_system_check(broken_rb)
        self.assertIsNot(healed_rb, broken_rb)

        healed_pt = u.decrypt_body(healed_rb)
        self.assertIsNotNone(healed_pt)
        flds = u.fields(healed_pt)

        f3 = [val for fn, wt, _, _, val in flds if fn == 3 and wt == 2]
        f10 = [val for fn, wt, _, _, val in flds if fn == 10 and wt == 2]
        f11 = [val for fn, wt, _, _, val in flds if fn == 11 and wt == 2]
        self.assertEqual(f3, [b'Prd'])
        self.assertEqual(f10, [b'dmmgames_coin_0001'])
        self.assertEqual(len(f11), 1)
        self.assertGreater(len(f11[0]), 0)

    def test_ensure_offline_system_check_leaves_valid_payload_untouched(self):
        u = self.unlock
        valid_pt = (
            u._ld(3, b'Prd')
            + u._ld(10, b'dmmgames_coin_0001')
            + u._ld(11, b'valid-api-token')
        )
        valid_rb = u.encrypt_body(valid_pt)
        result = self.cache_server.ensure_offline_system_check(valid_rb)
        self.assertIs(result, valid_rb)

    def test_sanitize_firebase_json_clamps_int32_overflow(self):
        raw_token = json.dumps({'expires_in': '2309558400', 'token_type': 'Bearer'}).encode('utf-8')
        fixed_token = json.loads(self.offline_proxy._sanitize_firebase_json(raw_token).decode('utf-8'))
        self.assertEqual(fixed_token['expires_in'], '315360000')
        self.assertEqual(fixed_token['token_type'], 'Bearer')

        raw_signin = json.dumps({'expiresIn': '2309558400', 'localId': 'p1'}).encode('utf-8')
        fixed_signin = json.loads(self.offline_proxy._sanitize_firebase_json(raw_signin).decode('utf-8'))
        self.assertEqual(fixed_signin['expiresIn'], '315360000')
        self.assertEqual(fixed_signin['localId'], 'p1')

    def test_sanitize_firebase_json_preserves_valid_and_non_json(self):
        valid = json.dumps({'expires_in': '3600'}).encode('utf-8')
        self.assertEqual(self.offline_proxy._sanitize_firebase_json(valid), valid)

        non_json = b'\x00\x01not-json'
        self.assertEqual(self.offline_proxy._sanitize_firebase_json(non_json), non_json)


if __name__ == '__main__':
    unittest.main(verbosity=2)
