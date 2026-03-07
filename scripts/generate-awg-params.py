#!/usr/bin/env python3
"""Generate unique AmneziaWG 2.0 obfuscation parameters.

Produces server-specific H1-H4 (ranges), S1-S4, Jc/Jmin/Jmax,
and I1-I5 (CPS / Custom Protocol Signature) values — critical
for DPI evasion in Russia.

Usage:
    python3 scripts/generate-awg-params.py
    python3 scripts/generate-awg-params.py --format=env
    python3 scripts/generate-awg-params.py --format=conf
    python3 scripts/generate-awg-params.py --format=both
    python3 scripts/generate-awg-params.py --cps          # include I1-I5 CPS
"""

from __future__ import annotations

import argparse
import secrets


def generate_h_values(*, use_ranges: bool = True) -> list[str]:
    """Generate 4 non-overlapping H1-H4 values.

    With *use_ranges=True* (default, recommended for Russia), each H value
    is a range like ``"100000000-200000000"`` so AWG picks a random value
    from the range per-packet, defeating DPI fingerprinting.
    With *use_ranges=False*, each H is a single integer (AWG 1.x style).

    Ranges are guaranteed non-overlapping with >= 100 000 gap between them.
    """
    if not use_ranges:
        values = sorted(secrets.randbelow(4_294_967_290) + 5 for _ in range(4))
        for i in range(1, len(values)):
            if values[i] - values[i - 1] < 100_000:
                values[i] = min(
                    values[i - 1] + 100_000 + secrets.randbelow(1_000_000),
                    4_294_967_295,
                )
        return [str(v) for v in values]

    # Generate 4 non-overlapping ranges within uint32 space
    max_val = 4_294_967_295
    range_width = 200_000_000  # each range spans ~200M
    gap = 100_000
    ranges: list[str] = []
    cursor = secrets.randbelow(500_000_000) + 5  # random start 5..~500M
    for _ in range(4):
        lo = cursor
        hi = min(lo + range_width + secrets.randbelow(range_width // 2), max_val)
        ranges.append(f"{lo}-{hi}")
        cursor = hi + gap + secrets.randbelow(100_000_000)
        if cursor >= max_val:
            cursor = max_val - range_width
    return ranges


def generate_s_values() -> dict[str, int]:
    """Generate S1-S4 padding values.

    Rules:
    - S1, S2, S3: 0-64
    - S4: 0-32
    - S1 + 56 != S2 (avoid Init/Response size collision)
    """
    s1 = secrets.randbelow(50) + 10  # 10-59
    s2 = secrets.randbelow(50) + 10  # 10-59
    # Ensure S1 + 56 != S2
    while s1 + 56 == s2:
        s2 = secrets.randbelow(50) + 10
    s3 = secrets.randbelow(50) + 10  # 10-59
    s4 = secrets.randbelow(20) + 5  # 5-24
    return {"S1": s1, "S2": s2, "S3": s3, "S4": s4}


def generate_j_values() -> dict[str, int]:
    """Generate Jc/Jmin/Jmax junk packet parameters."""
    jc = secrets.randbelow(8) + 4  # 4-12
    jmin = secrets.randbelow(100) + 50  # 50-150
    jmax = secrets.randbelow(400) + 200  # 200-600 (must be < MTU 1280)
    return {"Jc": jc, "Jmin": jmin, "Jmax": jmax}


def generate_i_values() -> dict[str, str]:
    """Generate I1-I5 Custom Protocol Signature (CPS) for QUIC mimicry.

    I1 — primary init disguise packet (QUIC-like header).
    I2..I5 — additional entropy packets (optional).
    Format tags: <b 0xHEX> static bytes, <r N> random bytes,
                 <t> timestamp, <c> counter.

    Returns dict with keys I1..I5; empty string means "not used".
    """
    # Build QUIC-like I1: version byte + random payload
    quic_version = secrets.token_hex(4)  # 4 random bytes as "version"
    i1 = f"<b 0xc7{quic_version}><r 50><t><c>"
    # I2: short random padding
    i2 = f"<r {secrets.randbelow(30) + 20}>"
    # I3-I5: empty by default (can be added for deeper obfuscation)
    return {"I1": i1, "I2": i2, "I3": "", "I4": "", "I5": ""}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate AWG 2.0 obfuscation params")
    parser.add_argument(
        "--format",
        choices=["env", "conf", "both"],
        default="both",
        help="Output format: env (.env), conf (awg0.conf), or both",
    )
    parser.add_argument(
        "--cps",
        action="store_true",
        help="Include I1-I5 CPS (Custom Protocol Signature) params for QUIC mimicry",
    )
    parser.add_argument(
        "--no-ranges",
        action="store_true",
        help="Use single H values instead of ranges (AWG 1.x style)",
    )
    args = parser.parse_args()

    h_vals = generate_h_values(use_ranges=not args.no_ranges)
    s_vals = generate_s_values()
    j_vals = generate_j_values()
    i_vals = generate_i_values() if args.cps else None

    if args.format in ("env", "both"):
        print("# ─── .env format ───────────────────────────────")
        print(f"AWG_JC={j_vals['Jc']}")
        print(f"AWG_JMIN={j_vals['Jmin']}")
        print(f"AWG_JMAX={j_vals['Jmax']}")
        print(f"AWG_S1={s_vals['S1']}")
        print(f"AWG_S2={s_vals['S2']}")
        print(f"AWG_S3={s_vals['S3']}")
        print(f"AWG_S4={s_vals['S4']}")
        for idx, v in enumerate(h_vals, 1):
            print(f"AWG_H{idx}={v}")
        if i_vals:
            for k in ("I1", "I2", "I3", "I4", "I5"):
                if i_vals[k]:
                    print(f"AWG_{k}={i_vals[k]}")
        print()

    if args.format in ("conf", "both"):
        print("# ─── awg0.conf format ──────────────────────────")
        print(f"Jc = {j_vals['Jc']}")
        print(f"Jmin = {j_vals['Jmin']}")
        print(f"Jmax = {j_vals['Jmax']}")
        print(f"S1 = {s_vals['S1']}")
        print(f"S2 = {s_vals['S2']}")
        print(f"S3 = {s_vals['S3']}")
        print(f"S4 = {s_vals['S4']}")
        for idx, v in enumerate(h_vals, 1):
            print(f"H{idx} = {v}")
        print()

    # I-params are CLIENT-SIDE only — print separately from server awg0.conf
    if i_vals and args.format in ("conf", "both"):
        print("# ─── Client-side only (I-params) ───────────────")
        print("# Add these to client configs ONLY, NOT to awg0.conf server section")
        for k in ("I1", "I2", "I3", "I4", "I5"):
            if i_vals[k]:
                print(f"{k} = {i_vals[k]}")
        print()

    print("# ─── Validation ────────────────────────────────")
    collision = (
        "OK (no collision)" if s_vals["S1"] + 56 != s_vals["S2"] else "COLLISION!"
    )
    print(f"# S1 + 56 = {s_vals['S1'] + 56}, S2 = {s_vals['S2']} → {collision}")
    s4_ok = "OK" if s_vals["S4"] <= 32 else "WARNING: exceeds max!"
    print(f"# S4 = {s_vals['S4']} ≤ 32 → {s4_ok}")
    jmax_ok = "OK" if j_vals["Jmax"] < 1280 else "WARNING: exceeds MTU!"
    print(f"# Jmax = {j_vals['Jmax']} < MTU 1280 → {jmax_ok}")
    h_type = (
        "ranges (recommended for Russia)" if not args.no_ranges else "single values"
    )
    print(f"# H1-H4 type: {h_type}")
    for idx, h in enumerate(h_vals, 1):
        print(f"#   H{idx} = {h}")
    if i_vals:
        i1_display = i_vals["I1"][:60] + ("..." if len(i_vals["I1"]) > 60 else "")
        print(f"# CPS I1 = {i1_display}")
    else:
        print("# CPS: disabled (use --cps to enable QUIC mimicry)")
    print()
    print("# IMPORTANT: Copy BOTH .env and awg0.conf values.")
    print("# They MUST match for clients to connect!")
    if i_vals:
        print("# I1-I5 are CLIENT-SIDE only — they go in client configs,")
        print("# NOT in the awg0.conf server [Interface] section.")


if __name__ == "__main__":
    main()
