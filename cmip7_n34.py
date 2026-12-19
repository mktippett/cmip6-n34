#!/usr/bin/env python
"""Compute the Niño 3.4 index from CMIP7 monthly surface temperature on ESGF.

References to the ESGF files go into a local virtual Zarr store; the index is then
computed by streaming. Each member is saved as soon as it is done, so reruns process
only new or updated members. Output: n34(member_id, time) in K, one NetCDF per
model/experiment. Run in the cmip7-arco environment.
"""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import dask
import xarray as xr

from cmip6_utils import append_run_summary, n34_average
from cmip7_utils import (
    EXPERIMENTS, STORE_DIR, TIME_DECODER, build_references, group_path, member_key,
    months_contiguous, open_member, open_repository, search_catalogs, select_grid,
    store_member, stored_paths, time_limit,
)

BRANDED_NAME = "ts_tavg-u-hxy-u"  # all-surface monthly mean (CMIP6 Amon.ts)
DEFAULT_DIR = Path(__file__).parent / "cmip7_n34_data"
ATTEMPTS = 3


class BadData(Exception):
    """Published data are incomplete; the member is dropped."""


def member_path(outdir, row):
    return outdir / "members" / (
        f"n34_{row.institution_id}_{row.source_id}_{row.experiment_id}_"
        f"{row.member_id}_{row.grid_label}_{row.version}.nc"
    )


def write_atomic(ds, path):
    tmp = path.with_suffix(".tmp")
    ds.to_netcdf(tmp, engine="h5netcdf", encoding={"n34": {"zlib": True}})
    tmp.rename(path)


def compute_member(repo, row, outdir, limit):
    """Stream one member, reduce it to the index and save it."""
    ts = open_member(repo, row, "ts", "K")
    if not months_contiguous(ts):
        raise BadData("missing or repeated months")
    for attempt in range(ATTEMPTS):
        try:
            with time_limit(limit):
                n34 = n34_average(ts).compute()
            break
        except Exception:
            if attempt == ATTEMPTS - 1:
                raise
            time.sleep(10 * 2**attempt)
    if n34.isnull().any():
        raise BadData("missing values")
    n34.attrs = {"long_name": "Nino 3.4 surface temperature", "units": "K"}
    write_atomic(n34.to_dataset(name="n34"), member_path(outdir, row))


def assemble(rows, outdir):
    """Combine saved members of one model/experiment. True if rewritten, None if empty."""
    rows = sorted((r for r in rows if member_path(outdir, r).exists()),
                  key=lambda r: member_key(r.member_id))
    if not rows:
        return None
    r0 = rows[0]
    path = outdir / f"n34_{r0.institution_id}_{r0.source_id}_{r0.experiment_id}.nc"
    ids = [r.dataset_id for r in rows]
    if path.exists():
        with xr.open_dataset(path, decode_times=TIME_DECODER) as old:
            if old.dataset_id.values.tolist() == ids:
                return False
    members = [xr.load_dataset(member_path(outdir, r), decode_times=TIME_DECODER) for r in rows]
    ds = xr.concat(members, dim="member_id", join="outer")
    ds = ds.assign_coords(
        member_id=[r.member_id for r in rows],
        parent_experiment_id=("member_id", [r.parent_experiment_id for r in rows]),
        parent_member_id=("member_id", [r.parent_member_id for r in rows]),
        grid_label=("member_id", [r.grid_label for r in rows]),
        version=("member_id", [r.version for r in rows]),
        dataset_id=("member_id", ids),
    )
    for name in ("experiment_id", "source_id", "institution_id"):
        ds[name] = getattr(r0, name)
    write_atomic(ds, path)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", nargs="+", help="Restrict to these source_ids")
    parser.add_argument("--experiment", nargs="+", choices=EXPERIMENTS, default=EXPERIMENTS)
    parser.add_argument("--member", nargs="+", help="Restrict to these member_ids")
    parser.add_argument("--max-members", type=int, help="First N members per experiment (pilot)")
    parser.add_argument("--connections", type=int, default=8, help="Chunks read at once")
    parser.add_argument("--time-limit", type=int, default=900, help="Seconds per read attempt")
    parser.add_argument("--outdir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--store", type=Path, default=STORE_DIR)
    args = parser.parse_args()
    (args.outdir / "members").mkdir(parents=True, exist_ok=True)
    dask.config.set(scheduler="threads", num_workers=args.connections)

    df = search_catalogs(BRANDED_NAME)
    df = select_grid(df[df["experiment_id"].isin(EXPERIMENTS)])
    available = df[df["experiment_id"].isin(args.experiment)]
    if args.source:
        unknown = set(args.source) - set(available["source_id"])
        if unknown:
            parser.error(f"no data for source_id: {', '.join(sorted(unknown))}")
        available = available[available["source_id"].isin(args.source)]
    print(f"Models: {available['source_id'].nunique()}, datasets: {len(available)}", flush=True)
    repo = open_repository(available, args.store)
    stored = stored_paths(repo, available)

    dropped, failed, empty = [], [], []
    n_written = n_existed = n_members = 0
    for key, group in available.groupby(["institution_id", "source_id", "experiment_id"]):
        rows = sorted(group.itertuples(), key=lambda r: member_key(r.member_id))
        wanted = [r for r in rows if not args.member or r.member_id in args.member]
        wanted = wanted[:args.max_members]
        todo = [r for r in wanted if not member_path(args.outdir, r).exists()]
        print(f"\n{' '.join(key)}: {len(rows)} available, {len(wanted)} requested, "
              f"{len(todo)} to compute", flush=True)
        with ThreadPoolExecutor(4) as pool:
            references = {r.member_id: pool.submit(build_references, r, "ts")
                          for r in todo if group_path(r) not in stored}
            for r in todo:
                start = time.time()
                try:
                    if r.member_id in references:
                        # Commits stay in this thread: local stores do not support concurrent ones
                        store_member(repo, r, references[r.member_id].result())
                    compute_member(repo, r, args.outdir, args.time_limit)
                    n_members += 1
                    print(f"  {r.member_id} ok ({time.time() - start:.0f} s)", flush=True)
                except BadData as err:
                    dropped.append((*key, r.member_id))
                    print(f"  {r.member_id} [DROPPED: {err}]", flush=True)
                except Exception as err:
                    failed.append((*key, r.member_id))
                    print(f"  {r.member_id} [FAILED: {type(err).__name__}: {' '.join(str(err).split())[:600]}]",
                          flush=True)
        # All saved members, including ones from earlier runs
        status = assemble(rows, args.outdir)
        if status is None:
            empty.append(key)
        elif status:
            n_written += 1
        else:
            n_existed += 1

    print(f"\nMembers computed: {n_members}; files written: {n_written}, unchanged: {n_existed}")
    print(f"Dropped (incomplete data): {len(dropped)}")
    print(f"Failed (rerun to retry): {len(failed)}")
    for item in failed:
        print("  " + " ".join(item))
    if args.outdir.resolve() == DEFAULT_DIR.resolve():
        label = "cmip7_n34.py" + (f" --max-members {args.max_members}" if args.max_members else "")
        append_run_summary(label + (f" ({len(failed)} failed)" if failed else ""),
                           n_written, n_existed, dropped, empty)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
