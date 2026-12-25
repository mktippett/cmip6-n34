#!/usr/bin/env python
"""Check the ESGF catalogs for new or changed CMIP7 ts, tas and pr data.

Reports, for all four CMIP7 outputs, members not yet computed and saved data that were
withdrawn, replaced or changed. Then compares every current dataset, including
experiments we do not process, with the snapshot from the last check and updates the
snapshot. Downloads no model data. Run in the cmip7-arco environment.
"""

import argparse
import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from cmip7_ar6 import VARIABLES
from cmip7_n34 import BRANDED_NAME
from cmip7_utils import (EXPERIMENTS, STORE_DIR, changed_file_counts, is_saved, member_key,
                         print_members, print_saved_changes, search_catalogs, select_grid,
                         stale_ids)

HERE = Path(__file__).parent
SNAPSHOT = HERE / "cmip7_catalog_snapshot.csv"
# branded name -> [(output directory, filename prefix)]
OUTPUTS = {BRANDED_NAME: [("cmip7_n34_data", "n34"), ("cmip7_n34r_data", "n34r")]}
OUTPUTS |= {name: [(dirname, prefix)] for name, _, dirname, prefix in VARIABLES.values()}

KEYS = ["branded_name", "institution_id", "source_id", "experiment_id", "member_id", "grid_label"]
COLUMNS = KEYS + ["version", "n_files", "first_seen"]


def known_exception(row):
    """Why a member is deliberately not computed, or None. See the specs' open items."""
    if row.source_id == "UKCM2a-0-HH":
        return "large download, decision deferred"
    if (row.source_id, row.branded_name, row.grid_label) == (
            "AWI-ESM3-4-2-veg-HR", "pr_tavg-u-hxy-u", "g122"):
        return "no regular lat/lon grid"
    return None


def report_outputs(name, df, store):
    """Print missing members and changed saved data for the outputs made from one variable."""
    current = select_grid(df[df["experiment_id"].isin(EXPERIMENTS)])
    rows = sorted(current.itertuples(), key=lambda r: (
        r.institution_id, r.source_id, r.experiment_id, member_key(r.member_id)))
    changed = changed_file_counts(current, store)
    for dirname, prefix in OUTPUTS[name]:
        print(f"\n=== {dirname} ({name})")
        missing = [r for r in rows if not is_saved(r, HERE / dirname, prefix)]
        print("To compute:")
        print_members([r for r in missing if known_exception(r) is None])
        skipped = {}
        for r in missing:
            if reason := known_exception(r):
                skipped.setdefault((r.source_id, reason), []).append(r)
        for (source, reason), members in skipped.items():
            print(f"  Known exception: {source}, {len(members)} members ({reason})")
        print_saved_changes(stale_ids(current, HERE / dirname, prefix), changed)


def read_snapshot(path):
    # Text only: automatic parsing would alter versions and could read a label as missing
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def make_snapshot(df, today, old=None):
    """Return the catalog state, keeping first_seen for versions already in old."""
    new = df.assign(n_files=df["files"].map(len).astype(str), version=df["version"].astype(str))
    if old is None:
        new["first_seen"] = today
    else:
        new = new.merge(old[KEYS + ["version", "first_seen"]], on=KEYS + ["version"], how="left",
                        validate="one_to_one")
        new["first_seen"] = new["first_seen"].fillna(today)
    return new[COLUMNS].sort_values(KEYS).reset_index(drop=True)


def compare(old, new):
    """Return {kind of change: datasets} between two snapshots."""
    both = old.merge(new, on=KEYS, how="outer", suffixes=("_old", "_new"), indicator="found",
                     validate="one_to_one")
    kept = both["found"] == "both"
    same_version = both["version_old"] == both["version_new"]
    return {
        "Added": both[both["found"] == "right_only"],
        "Withdrawn": both[both["found"] == "left_only"],
        "New version": both[kept & ~same_version],
        "File count changed, same version": both[
            kept & same_version & (both["n_files_old"] != both["n_files_new"])],
    }


def print_changes(changes):
    for kind, rows in changes.items():
        print(f"{kind}: {len(rows)}")
        groups = rows.groupby(["source_id", "experiment_id", "branded_name", "grid_label"])
        for (source, experiment, name, grid), group in groups:
            members = sorted(group["member_id"], key=member_key)
            shown = " ".join(members[:5]) + (" ..." if len(members) > 5 else "")
            note = "" if experiment in EXPERIMENTS else " [not in our experiment list]"
            print(f"  {source} {experiment} {name.split('_')[0]} {grid}: "
                  f"{len(members)} ({shown}){note}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--store", type=Path, default=STORE_DIR)
    args = parser.parse_args()

    # A failed search raises here, before anything is compared or saved
    with ThreadPoolExecutor(len(OUTPUTS)) as pool:
        found = dict(zip(OUTPUTS, pool.map(search_catalogs, OUTPUTS)))
    if empty := [name for name, df in found.items() if df.empty]:
        raise RuntimeError(f"Catalogs returned no datasets for {', '.join(empty)}")

    for name, df in found.items():
        report_outputs(name, df, args.store)

    today = datetime.date.today().isoformat()
    catalog = pd.concat(found.values(), ignore_index=True)
    print("\n=== All experiments, compared with the last snapshot")
    if args.snapshot.exists():
        old = read_snapshot(args.snapshot)
        new = make_snapshot(catalog, today, old)
        print_changes(compare(old, new))
        if new.equals(old):
            print(f"Snapshot unchanged: {len(new)} datasets")
            return
    else:
        new = make_snapshot(catalog, today)
        print("No earlier snapshot: this one is the baseline")
    tmp = args.snapshot.with_name(args.snapshot.name + ".tmp")
    new.to_csv(tmp, index=False)
    tmp.replace(args.snapshot)
    print(f"Snapshot saved: {len(new)} datasets, {args.snapshot}")


if __name__ == "__main__":
    main()
