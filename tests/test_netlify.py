import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_netlify_toml_defines_security_headers():
    config = tomllib.loads((ROOT / "netlify.toml").read_text(encoding="utf-8"))
    headers = config.get("headers", [])
    global_blocks = [block for block in headers if block.get("for") == "/*"]
    assert global_blocks, 'expected [[headers]] block with for = "/*" in netlify.toml'

    values = {}
    for block in global_blocks:
        values.update(block.get("values", {}))
    expected = {
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; upgrade-insecure-requests"
        ),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    }

    for name, expected_value in expected.items():
        assert values.get(name) == expected_value
