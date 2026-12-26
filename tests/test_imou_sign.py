from __future__ import annotations

from app.imou import build_payload, build_system, derive_password, make_sign

VECTOR_SECRET = "test123456789test123456789"
VECTOR_TIME = 1706511734
VECTOR_NONCE = "f5a1ae2d-c09c-4d39-a744-83a5c2c653c2"
VECTOR_PASSWORD = "1f2da89b2fab404859f02bcc80e8521bc7a63af3e5b1da5318f7cf7c56836b09"
VECTOR_SIGN = "xjhCQBoJ9hRDsCjyDcHjtDNzRZ3ZJezcawsfWeiaoxU="


def test_standard_sign_vector_password():
    assert derive_password(VECTOR_SECRET) == VECTOR_PASSWORD


def test_standard_sign_vector_sign():
    assert make_sign(VECTOR_SECRET, VECTOR_TIME, VECTOR_NONCE) == VECTOR_SIGN


def test_system_fields_exact_and_no_secret_leak():
    system = build_system(
        "lcdtestapp", VECTOR_SECRET, timestamp=VECTOR_TIME, nonce=VECTOR_NONCE
    )
    assert system == {
        "ver": "1.0",
        "appId": "lcdtestapp",
        "sign": VECTOR_SIGN,
        "time": VECTOR_TIME,
        "nonce": VECTOR_NONCE,
    }
    assert "appSecret" not in system
    assert VECTOR_SECRET not in str(system)
    assert isinstance(system["time"], int)


def test_build_payload_structure_and_unique_id():
    payload = build_payload(
        "lcdtestapp",
        VECTOR_SECRET,
        {"token": "At_xxx", "page": 1},
        timestamp=VECTOR_TIME,
        nonce=VECTOR_NONCE,
        request_id="fixed-id",
    )
    assert payload["id"] == "fixed-id"
    assert payload["params"] == {"token": "At_xxx", "page": 1}
    assert payload["system"]["sign"] == VECTOR_SIGN
    assert set(payload.keys()) == {"system", "id", "params"}

    payload2 = build_payload("lcdtestapp", VECTOR_SECRET, {})
    assert payload2["id"] and payload2["id"] != payload["id"]
    assert payload2["params"] == {}


def test_sign_changes_with_any_input():
    base = make_sign(VECTOR_SECRET, VECTOR_TIME, VECTOR_NONCE)
    assert make_sign(VECTOR_SECRET, VECTOR_TIME + 1, VECTOR_NONCE) != base
    assert make_sign(VECTOR_SECRET, VECTOR_TIME, VECTOR_NONCE + "x") != base
    assert make_sign(VECTOR_SECRET + "x", VECTOR_TIME, VECTOR_NONCE) != base
