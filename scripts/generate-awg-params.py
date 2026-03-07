#!/usr/bin/env python3
"""Generate unique AmneziaWG 2.0 obfuscation parameters.

Produces server-specific H1-H4, S1-S4, Jc/Jmin/Jmax values with
non-overlapping header ranges — critical for DPI evasion in Russia.

Usage:
    python3 scripts/generate-awg-params.py
    python3 scripts/generate-awg-params.py --format=env
    python3 scripts/generate-awg-params.py --format=conf
    python3 scripts/generate-awg-params.py --format=both
"""

from __future__ import annotations

import argparse
import secrets
import sys


def generate_h_values() -> list[int]:
    """Generate 4 non-overlapping random uint32 values for H1-H4."""
    values = sorted(secrets.randbelow(4_294_967_295) for _ in range(4))
    # Ensure minimum separation of 100_000 between values
    for i in range(1, len(values)):
        if values[i] - values[i - 1] < 100_000:
            values[i] = min(values[i - 1] + 100_000 + secrets.randbelow(1_000_000), 4_294_967_295)
    return values


def generate_s_values() -> dict[str, int]:
    """Generate S1-S4 padding values.

    Rules:
    - S1, S2, S3: 0-64
    - S4: 0-32
    - S1 + 56 != S2 (avoid Init/Response size collision)
    """
    s1 = secrets.randbelow(50) + 10  # 10-60
    s2 = secrets.randbelow(50) + 10  # 10-60
    # Ensure S1 + 56 != S2
    while s1 + 56 == s2:
        s2 = secrets.randbelow(50) + 10
    s3 = secrets.randbelow(50) + 10  # 10-60
    s4 = secrets.randbelow(20) + 5   # 5-25
    return {"S1": s1, "S2": s2, "S3": s3, "S4": s4}


def generate_j_values() -> dict[str, int]:
    """Generate Jc/Jmin/Jmax junk packet parameters."""
    jc = secrets.randbelow(8) + 4     # 4-12
    jmin = secrets.randbelow(100) + 50  # 50-150
    jmax = secrets.randbelow(400) + 200  # 200-600 (must be < MTU 1280)
    return {"Jc": jc, "Jmin": jmin, "Jmax": jmax}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate AWG 2.0 obfuscation params")
    parser.add_argument(
        "--format",
        choices=["env", "conf", "both"],
        default="both",
        help="Output format: env (.env), conf (awg0.conf), or both",
    )
    args = parser.parse_args()

    h_vals = generate_h_values()
    s_vals = generate_s_values()
    j_vals = generate_j_values()

    if args.format in ("env", "both"):
        print("# ─── .env format ───────────────────────────────")
        print(f"AWG_JC={j_vals['Jc']}")
        print(f"AWG_JMIN={j_vals['Jmin']}")
        print(f"AWG_JMAX={j_vals['Jmax']}")
        print(f"AWG_S1={s_vals['S1']}")
        print(f"AWG_S2={s_vals['S2']}")
        for i, v in enumerate(h_vals, 1):
            print(f"AWG_H{i}={v}")
        print()

    if args.format in ("conf", "both"):
        print("# ─── awg0.conf format ──────────────────────────")
        print(f"Jc = {j_vals['Jc']}")
        print(f"Jmin = {j_vals['Jmin']}")
        print(f"Jmax = {j_vals['Jmax']}")
        print(f"S1 = {s_vals['S1']}")
        print(f"S2 = {s_vals['S2']}")
        print(f"S3 = {s_vals.get('S3', 30)}")
        print(f"S4 = {s_vals.get('S4', 20)}")
        for i, v in enumerate(h_vals, 1):
            print(f"H{i} = {v}")
        print()

    print("# ─── Validation ────────────────────────────────")
    print(f"# S1 + 56 = {s_vals['S1'] + 56}, S2 = {s_vals['S2']} → {'OK (no collision)' if s_vals['S1'] + 56 != s_vals['S2'] else 'COLLISION!'}")
    print(f"# Jmax = {j_vals['Jmax']} < MTU 1280 → {'OK' if j_vals['Jmax'] < 1280 else 'WARNING: exceeds MTU!'}")
    h_sorted = sorted(h_vals)
    min_gap = min(h_sorted[i + 1] - h_sorted[i] for i in range(len(h_sorted) - 1))
    print(f"# H1-H4 min gap = {min_gap} → {'OK (well separated)' if min_gap > 10000 else 'WARNING: too close!'}")
    print()
    print("# IMPORTANT: Copy BOTH .env and awg0.conf values.")
    print("# They MUST match for clients to connect!")


if __name__ == "__main__":
    main()
