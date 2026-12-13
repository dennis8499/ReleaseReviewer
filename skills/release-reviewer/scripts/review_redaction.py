"""Mask credential values in rendered output without changing frozen evidence."""
import re


SECRET_FIELD = re.compile(
    r"(?:[\w.-]{1,128}[_.-])?(?:password|passwd|pwd|(?:api|access|refresh|auth|id)?token|"
    r"api[_-]?key|(?:client)?secret|access[_-]?key|(?:proxy-)?authorization)", re.I)
QUOTED = r"""\"(?:\\[\s\S]|[^"\\])*\"|'(?:\\[\s\S]|[^'\\])*'"""
ESCAPED_QUOTED = r"""\\+"[^"]*\\"|\\+'[^']*\\'"""
BEARER = re.compile(rf"""\bBearer\s+(?:{ESCAPED_QUOTED}|{QUOTED}|["']?[^\s"',;]+)""", re.I)
PRIVATE_KEY = re.compile(
    r"-----BEGIN[^\r\n]{0,96}?PRIVATE KEY-----.*?(?:-----END[^\r\n]{0,96}?PRIVATE KEY-----|\Z)", re.I | re.S)
AUTHORIZATION = re.compile(
    rf"""(\b(?:proxy-)?authorization["']?[ \t]*[:=]\s*)(?:{QUOTED}|[^\r\n;]+)""", re.I)
SECRET_ASSIGNMENT = re.compile(
    rf"""(\b{SECRET_FIELD.pattern}\b["']?\s*[=:]\s*)(?:{QUOTED}|[^;,\s&]+)""", re.I)
# Only start at the beginning of a scheme, even in a long malformed field.
URI_CREDENTIALS = re.compile(r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.I)
# A two-part Authorization:value is indistinguishable from a header.
AUTH_KEY = re.compile(r"Authorization:(?!Basic:|Bearer:|Digest:|ApiKey:)[\w.-]+(?::[\w.-]+)+", re.I)


def configuration_key(name):
    """Only structured key fields may disambiguate hierarchical Authorization names."""
    if (isinstance(name, str) and AUTH_KEY.fullmatch(name)
            and not SECRET_ASSIGNMENT.search(name.partition(":")[2])):
        return name
    return redact(name)


def multiline_bearer_lines(text, *, legacy=False):
    """Identify continuations even when the cited range omits the header."""
    separator = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]" if legacy else "\n")
    lines = set()
    pos, line = 0, 1
    for match in BEARER.finditer(text):
        if not separator.search(text, match.start(), match.end()):
            continue
        line += sum(1 for _ in separator.finditer(text, pos, match.start()))
        end = line + sum(1 for _ in separator.finditer(text, match.start(), match.end()))
        lines.update(range(line, end + 1))
        pos, line = match.end(), end
    return lines


def redact(value):
    """Also handle credentials in prose, including quoted JSON and connection strings."""
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if isinstance(key, str) and SECRET_FIELD.fullmatch(key):
                result[key] = "[已遮蔽]"
            elif key == "configuration_keys" and isinstance(item, list):
                result[key] = [configuration_key(name) for name in item]
            else:
                result[key] = redact(item)
        return result
    if not isinstance(value, str):
        return value
    value = PRIVATE_KEY.sub("[私鑰內容已省略]", value)
    # Consume the scheme and credential together before a generic key can
    # consume just the word "Bearer" and leave the credential behind.
    value = BEARER.sub("[已遮蔽]", value)
    value = AUTHORIZATION.sub(r"\1[已遮蔽]", value)
    value = SECRET_ASSIGNMENT.sub(r"\1[已遮蔽]", value)
    return URI_CREDENTIALS.sub(r"\1[已遮蔽]@", value) if "://" in value else value
