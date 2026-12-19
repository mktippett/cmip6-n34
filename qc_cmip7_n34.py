#!/usr/bin/env python
"""QC check for the CMIP7 Niño 3.4 files.

Checks per member:
  1. Physical range: min < 250 K or max > 315 K
  2. Near-zero variance: std < 0.1 K
  3. Missing months inside the record
  4. Scenario start: must follow the historical run with the same realization number
     by one month, and the step must not exceed that run's largest December-to-January
     change. The catalog's parent label is not used, because some are wrong; labels
     that disagree are listed.
"""

import argparse
from pathlib import Path

import xarray as xr

from cmip7_utils import TIME_DECODER, member_key, months_contiguous

RANGE_MIN = 250.0   # K
RANGE_MAX = 315.0   # K
STD_MIN   = 0.1     # K


def load_series(ds, member_id):
    """One member without the NaN padding added where members differ in length."""
    return ds.n34.sel(member_id=member_id).dropna("time")


def year_month(t):
    return f"{t.year:04d}-{t.month:02d}"


def same_realization(historical, member_id):
    """The one historical member with the same realization number, or None."""
    matches = [m for m in historical.member_id.values
               if member_key(m)[0] == member_key(member_id)[0]]
    return matches[0] if len(matches) == 1 else None


def check_join(scenario, parent):
    """Return a list of problems at the historical-to-scenario join."""
    last, first = parent.time.max().item(), scenario.time.min().item()
    joined = xr.concat(
        [parent.sel(time=[last]).reset_coords(drop=True),
         scenario.sel(time=[first]).reset_coords(drop=True)], dim="time")
    if not months_contiguous(joined):
        return [f"historical ends {year_month(last)} but scenario starts {year_month(first)}"]
    step = float(abs(joined.diff("time")).max())
    changes = abs(parent.diff("time"))
    largest = float(changes.where(changes.time.dt.month == 1).max())
    if step > largest:
        return [f"step at scenario start {step:.2f} K > largest Dec-Jan change {largest:.2f} K"]
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path(__file__).parent / "cmip7_n34_data")
    args = parser.parse_args()

    files = sorted(args.dir.glob("n34_*.nc"))
    print(f"Checking {len(files)} files in {args.dir}\n")
    data = {p.stem: xr.load_dataset(p, decode_times=TIME_DECODER) for p in files}
    flags, unchecked, mislabeled, n_joins = [], [], [], 0

    for stem, ds in data.items():
        experiment_id = ds.experiment_id.item()
        spans = set()
        for member_id in ds.member_id.values:
            ts = load_series(ds, member_id)
            mn, mx, std = float(ts.min()), float(ts.max()), float(ts.std())
            spans.add(f"{year_month(ts.time.min().item())}..{year_month(ts.time.max().item())}")
            reasons = []
            if mn < RANGE_MIN or mx > RANGE_MAX:
                reasons.append(f"range [{mn:.1f}, {mx:.1f}] K outside [{RANGE_MIN}, {RANGE_MAX}]")
            if std < STD_MIN:
                reasons.append(f"std {std:.4f} K < {STD_MIN}")
            if not months_contiguous(ts):
                reasons.append("missing or repeated months")
            if experiment_id.startswith("scen7"):
                label = ts.parent_member_id.item()
                parent = data.get(stem.replace(experiment_id, "historical"))
                parent_id = None if parent is None else same_realization(parent, member_id)
                if parent_id is None:
                    unchecked.append(f"{stem} {member_id}")
                else:
                    n_joins += 1
                    reasons += check_join(ts, load_series(parent, parent_id))
                    if label != parent_id:
                        mislabeled.append(f"{stem} {member_id}: catalog says "
                                          f"{label or 'nothing'}, checked against {parent_id}")
            flags += [f"{stem}  {member_id}  —  {r}" for r in reasons]
        print(f"{stem}: {ds.sizes['member_id']} members, {', '.join(sorted(spans))}, "
              f"mean {float(ds.n34.mean()):.2f} K")

    print(f"\n{'─' * 60}")
    print(f"Scenario joins checked: {n_joins}; no matching historical run: {len(unchecked)}")
    for item in unchecked:
        print(f"  {item}")
    print(f"Catalog parent label differs: {len(mislabeled)}")
    for item in mislabeled:
        print(f"  {item}")
    print(f"Flags: {len(flags)}" if flags else "No flags — all members passed.")
    for flag in flags:
        print(f"  FLAG  {flag}")


if __name__ == "__main__":
    main()
