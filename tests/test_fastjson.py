import unittest_sandbox  # noqa: F401
import json
import math
import unittest

import fastjson


class FastJsonTest(unittest.TestCase):
    def test_loads_matches_json_also_where_orjson_refuses(self):
        for text in ('{"a": [1, 2.5, "ü", null, true]}', '[NaN]', '[123456789012345678901234567890]',
                     '"\\ud800"', b'{"bytes": 1}'):
            got, want = fastjson.loads(text), json.loads(text)
            if text == '[NaN]':
                self.assertTrue(math.isnan(got[0]))
            else:
                self.assertEqual(got, want)

    def test_loads_raises_like_json(self):
        with self.assertRaises(ValueError):
            fastjson.loads('{broken')

    def test_dumps_round_trips_and_falls_back(self):
        value = {"rows": [{"k": "prompt", "text": "ü"}], 3: "int key"}
        self.assertEqual(json.loads(fastjson.dumps(value)), {"rows": [{"k": "prompt", "text": "ü"}], "3": "int key"})
        big = {"n": 123456789012345678901234567890}
        self.assertEqual(json.loads(fastjson.dumps(big)), big)
        with self.assertRaises(TypeError):
            fastjson.dumps({"s": {1, 2}})


if __name__ == "__main__":
    unittest.main()
