"""Encode the publication counts with BCIR's ASN.1 front end, IF-3 and DER."""

from functools import cache

from bridge import c

SCHEMA = """Grounding DEFINITIONS AUTOMATIC TAGS ::= BEGIN
Panel ::= SEQUENCE {
  profile INTEGER (0..23), seed INTEGER (1..1000),
  families INTEGER (1..1000000), questions INTEGER (1..1000000),
  correct INTEGER (0..1000000), refused INTEGER (0..1000000),
  missing INTEGER (0..1000000), unsupported INTEGER (0..1000000),
  panelDigest OCTET STRING (SIZE (32))
}
Ledger ::= SEQUENCE (SIZE (1..1000)) OF Panel
END
"""


@cache
def schema():
    from bcir.frontends.asn1 import compile_module

    return compile_module(SCHEMA, "grounding.asn1").module.types


def round_trip(kind, value):
    from bcir.asn1.admit import violations
    from bcir.asn1.codec import Strictness
    from bcir.asn1.der import require_der
    from bcir.asn1.tlv import decode_one, encode_tlv

    c.require(not violations(kind, value), "ASN.1 value not admitted")
    raw = encode_tlv(kind.encode(value))
    tlv = decode_one(raw)
    require_der(tlv, schema=True)
    decoded = kind.decode(tlv, strictness=Strictness.DER)
    c.require(
        decoded == value
        and not violations(kind, decoded)
        and encode_tlv(kind.encode(decoded)) == raw,
        "DER round trip",
    )
    return raw


def exercise():
    from bcir.asn1.admit import violations
    from bcir.asn1.generate import random_value

    kind = schema()["Panel"]
    for seed in range(64):
        value = random_value(kind, seed)
        round_trip(kind, value)
        for bad in ({"profile": 24}, {"panelDigest": b"x"}, {"seed": 0}):
            c.require(violations(kind, value | bad), "constraint not enforced")


def pack(rows):
    records = []
    for r in rows:
        if r["arm"] == "verified" and r["skill"] == "binding":
            records.append(
                {
                    "profile": c.SCRIPTS.index(r["panel"]),
                    "seed": r["seed"],
                    "families": r["families"],
                    "questions": r["n"],
                    "correct": r["correct"],
                    "refused": r["abstained"],
                    "missing": r["unanswerable"],
                    "unsupported": r["unsupported"],
                    "panelDigest": bytes.fromhex(c.sha(c.obj(r))),
                }
            )
    c.require(
        len(records) == len(c.SEEDS) * len(c.SCRIPTS), "incomplete publication ledger"
    )
    return round_trip(schema()["Ledger"], records)
