"""JSON parsing for the hot paths (transcript lines, the usage ledger, search): orjson when it is installed,
the standard library otherwise. Any text orjson refuses (NaN, integers beyond 64 bits, a lone surrogate) goes
to json.loads, so the result is always what json.loads gives."""
import json


try:
    import orjson
except ImportError:          # Simmer builds or a bare checkout without it: same results, slower
    orjson = None


def dumps(value):
    """-> UTF-8 JSON bytes. orjson writes compact UTF-8 (the page parses it the same); anything it cannot
    serialize goes to json.dumps, which keeps its own behaviour, errors included."""
    if orjson is not None:
        try:
            return orjson.dumps(value, option=orjson.OPT_NON_STR_KEYS)
        except (TypeError, orjson.JSONEncodeError):
            pass
    return json.dumps(value).encode()


# Every digit becomes "0", everything else a space: 19 zeros in a row mean a number orjson may not keep exact.
# (bytes.translate and "in" run in C; a regex for the same is ten times slower than orjson itself.)
_DIGITS = bytes(48 if 48 <= i <= 57 else 32 for i in range(256))
_LONG_RUN = b"0" * 19


def loads(data):
    # orjson turns an integer beyond 64 bits into a float where json keeps it exact: such text goes to json.
    raw = data.encode() if isinstance(data, str) else data
    if orjson is not None and _LONG_RUN not in raw.translate(_DIGITS):
        try:
            return orjson.loads(raw)
        except orjson.JSONDecodeError:
            pass
    return json.loads(data)
