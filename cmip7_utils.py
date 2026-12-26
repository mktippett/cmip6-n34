"""Shared utilities for CMIP7 scripts: ESGF catalog search, virtual Zarr store, driver.

The store (Icechunk) holds only references to byte ranges in the NetCDF files on the
ESGF servers. Nothing global is saved locally; data are streamed when computed.
Run in the cmip7-arco environment (environment-cmip7.yml).
"""

import argparse
import multiprocessing
import re
import signal
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import dask
import icechunk
import numpy as np
import pandas as pd
import virtualizarr
import xarray as xr
import zarr
from obspec_utils.protocols import ReadableStore
from obspec_utils.registry import ObjectStoreRegistry
from obstore.store import from_url
from pystac_client import Client
from virtualizarr.parsers import HDFParser

from cmip6_utils import append_run_summary, convert_to_cftime_no_leap, standardize_lonlat

STAC_URLS = ["https://discovery.east.esgf.io", "https://discovery.west.esgf.io"]
STORE_DIR = Path(__file__).parent / "cmip7_refs.icechunk"
# Concentration-driven runs only; esm-* (emissions-driven) experiments are not included.
EXPERIMENTS = [
    "historical", "piControl", "1pctCO2", "abrupt-4xCO2",
    "scen7-h", "scen7-m", "scen7-vl",
]
TIME_BOUNDS = ["time_bnds", "time_bounds"]
COORDS = ["time", "lat", "lon", "latitude", "longitude"]
TIME_DECODER = xr.coders.CFDatetimeCoder(use_cftime=True)
ATTEMPTS = 3  # reads per segment
SEGMENT_CHUNKS = 40  # time chunks per segment
HEADER_PROCESSES = 4  # most files whose headers are read at once
MIN_CATALOG_RATIO = 0.9  # smallest accepted ratio of the two catalogs' dataset counts


# --- Catalog ---------------------------------------------------------------

def member_key(member_id):
    """Sort key for variant labels, so that r2 precedes r10."""
    return tuple(int(n) for n in re.findall(r"\d+", member_id))


def search_catalogs(branded_name, frequency="mon", region="glb", attempts=3):
    """Return one row per current dataset found in the East or West catalog.

    Both catalogs must answer, with similar numbers of datasets: they are not
    identical, so a partial search could silently remove members from the output.
    """
    query = {"variable_branded_name": branded_name, "frequency": frequency, "region": region}
    cql = {"op": "and", "args": [
        {"op": "=", "args": [{"property": f"properties.cmip7:{k}"}, v]} for k, v in query.items()
    ]}
    found, counts = {}, {}
    for url in STAC_URLS:
        for attempt in range(attempts):
            try:
                items = list(Client.open(url, timeout=90).search(
                    collections=["CMIP7"], filter=cql, filter_lang="cql2-json",
                    method="POST", limit=200,
                ).items_as_dicts())
                if not items:
                    raise ValueError("the catalog returned no datasets")
                break
            except Exception as err:
                if attempt == attempts - 1:
                    raise RuntimeError(f"Catalog search failed: {url}") from err
                time.sleep(5 * 2**attempt)
        print(f"{url}: {len(items)} datasets")
        counts[url] = len(items)
        for item in items:
            found.setdefault(item["id"], []).append(item)
    if min(counts.values()) < MIN_CATALOG_RATIO * max(counts.values()):
        raise RuntimeError(f"Catalogs disagree, one may be incomplete: {counts}")

    rows = []
    for dataset_id, copies in found.items():
        # Excluded if either catalog marks it superseded or retracted
        if any(c["properties"].get("retracted") or c["properties"].get("latest") is False
               for c in copies):
            continue
        p = copies[0]["properties"]
        rows.append({
            "institution_id": p["cmip7:institution_id"],
            "source_id": p["cmip7:source_id"],
            "experiment_id": p["cmip7:experiment_id"],
            "member_id": p["cmip7:variant_label"],
            "branded_name": p["cmip7:variable_branded_name"],
            "grid_label": p["cmip7:grid_label"],
            "version": p["version"],
            "parent_experiment_id": p.get("cmip7:parent_experiment_id") or "",
            "parent_member_id": p.get("cmip7:parent_variant_label") or "",
            "dataset_id": dataset_id,
            "files": netcdf_files(copies),
            "gigabytes": download_size(copies),
        })
    df = pd.DataFrame(rows)
    keys = ["institution_id", "source_id", "experiment_id", "member_id", "grid_label"]
    return df.sort_values("version").drop_duplicates(keys, keep="last").reset_index(drop=True)


def netcdf_files(copies):
    """Map file name -> list of HTTPS URLs, merging the catalogs' copies and replicas."""
    files = {}
    for item in copies:
        for name, asset in item["assets"].items():
            if asset.get("type") != "application/netcdf":
                continue
            urls = files.setdefault(name, [])
            hrefs = [asset["href"]]
            hrefs += [a.get("href", "") for a in (asset.get("alternate") or {}).values()]
            for href in hrefs:
                if href.startswith("https://") and "app.globus.org" not in href \
                        and href not in urls:
                    urls.append(href)
    return files


def download_size(copies):
    """Total size in GB of a dataset's files; NaN if the catalogs omit any size."""
    sizes = {}
    for item in copies:
        for name, asset in item["assets"].items():
            if asset.get("type") == "application/netcdf":
                sizes[name] = sizes.get(name) or asset.get("file:size")
    return sum(size or np.nan for size in sizes.values()) / 1e9


# Grids without lat/lon dimensions, where the same data are also published on a regular grid
UNSTRUCTURED_GRIDS = {("IPSL-CM7A", "g243")}


def select_grid(df):
    """Keep one regular grid per model: the one with the most datasets (ties: first label).

    Prints the members that are published only on a grid that is not kept.
    """
    published = df
    unstructured = pd.MultiIndex.from_frame(df[["source_id", "grid_label"]]).isin(UNSTRUCTURED_GRIDS)
    df = df[~unstructured]
    counts = (
        df.groupby(["institution_id", "source_id", "grid_label"]).size().reset_index(name="n")
        .sort_values(["n", "grid_label"], ascending=[False, True])
    )
    best = counts.drop_duplicates(["institution_id", "source_id"]).drop(columns="n")
    selected = df.merge(best, on=["institution_id", "source_id", "grid_label"])

    member = ["institution_id", "source_id", "experiment_id", "member_id"]
    kept = pd.MultiIndex.from_frame(selected[member])
    lost = published[~pd.MultiIndex.from_frame(published[member]).isin(kept)]
    for key, group in lost.groupby(["source_id", "experiment_id", "grid_label"]):
        print(f"WARNING: not processed, published only on another grid: {' '.join(key)}: "
              f"{' '.join(sorted(group['member_id'], key=member_key))}")
    return selected


# --- Virtual store ---------------------------------------------------------

def host(url):
    return "/".join(url.split("/")[:3]) + "/"


def open_repository(df, path=STORE_DIR):
    """Open (or create) the store with read access to every server listed in df.

    All Icechunk version-dependent calls for opening the store are here.
    """
    hosts = {host(u) for files in df["files"] for urls in files.values() for u in urls}
    storage = icechunk.local_filesystem_storage(str(path))
    if icechunk.Repository.exists(storage):
        config = icechunk.Repository.fetch_config(storage) or icechunk.RepositoryConfig.default()
        hosts |= set(config.virtual_chunk_containers or {})
        open_or_create = icechunk.Repository.open
    else:
        config = icechunk.RepositoryConfig.default()
        open_or_create = icechunk.Repository.create
    for prefix in hosts:
        config.set_virtual_chunk_container(
            icechunk.VirtualChunkContainer(url_prefix=prefix, store=icechunk.http_store()))
    repo = open_or_create(
        storage, config=config,
        authorize_virtual_chunk_access={h: icechunk.credentials.HttpAccess for h in hosts},
    )
    repo.save_config()
    return repo


def group_path(row):
    return "/".join([row.source_id, row.experiment_id, row.member_id,
                     row.branded_name, row.grid_label, f"v{row.version}"])


def stored_paths(repo, df):
    """Return the subset of group paths for df's rows that are already in the store."""
    try:
        root = zarr.open_group(repo.readonly_session("main").store, mode="r")
    except FileNotFoundError:  # new, empty store
        return set()
    return {path for path in map(group_path, df.itertuples()) if path in root}


class HeaderStore(ReadableStore):
    """Read access to one server that answers repeated reads from memory.

    The parser fetches the header in 1 MB blocks (get_ranges). The coordinates are then
    read separately, usually from the same blocks; without this each is a new request.
    """

    def __init__(self, store):
        self._store = store
        self._blocks = []  # (path, first byte, data)

    def __getattr__(self, name):
        return getattr(self._store, name)

    def _saved(self, path, start, end, length):
        end = start + length if end is None else end
        for block_path, first, data in self._blocks:
            if block_path == path and first <= start and end <= first + len(data):
                return data[start - first:end - first]
        return None

    def get_ranges(self, path, *, starts, ends=None, lengths=None, **kwargs):
        blocks = self._store.get_ranges(path, starts=starts, ends=ends, lengths=lengths, **kwargs)
        self._blocks += [(path, first, bytes(data)) for first, data in zip(starts, blocks)]
        return blocks

    def get_range(self, path, *, start, end=None, length=None):
        data = self._saved(path, start, end, length)
        return self._store.get_range(path, start=start, end=end, length=length) if data is None else data

    async def get_range_async(self, path, *, start, end=None, length=None):
        data = self._saved(path, start, end, length)
        if data is None:
            data = await self._store.get_range_async(path, start=start, end=end, length=length)
        return data

    # Defined by the protocol, so __getattr__ does not reach them
    def get(self, path, **kwargs):
        return self._store.get(path, **kwargs)

    async def get_async(self, path, **kwargs):
        return await self._store.get_async(path, **kwargs)

    async def get_ranges_async(self, path, **kwargs):
        return await self._store.get_ranges_async(path, **kwargs)

    def head(self, path):
        return self._store.head(path)

    async def head_async(self, path):
        return await self._store.head_async(path)


def read_header(name, urls, variable):
    """Read the header of one file; return a virtual dataset with real coordinates."""
    errors = []
    for url in urls * 2:  # each replica, then once more
        try:
            registry = ObjectStoreRegistry({host(url).rstrip("/"): HeaderStore(from_url(host(url)))})
            vds = virtualizarr.open_virtual_dataset(
                url, registry=registry, parser=HDFParser(),
                loadable_variables=COORDS + TIME_BOUNDS,
            )
            vds = vds[[variable] + [b for b in TIME_BOUNDS if b in vds.variables]]
            return vds.assign_attrs(source_host=host(url))
        except Exception as err:
            errors.append(f"{type(err).__name__}: {str(err)[:150]}")
            time.sleep(5)
    raise OSError(f"{name}: {errors[-1] if errors else 'no HTTPS link'}")


def header_pool(connections):
    """Processes for read_header. Threads do not help: h5py runs one call at a time."""
    return ProcessPoolExecutor(min(HEADER_PROCESSES, connections),
                               mp_context=multiprocessing.get_context("spawn"))


def submit_headers(pool, row, variable):
    """Queue the header reads of one member; return one future per file, in time order."""
    return [pool.submit(read_header, name, urls, variable) for name, urls in sorted(row.files.items())]


def collect_headers(futures):
    """Wait for one member's headers; if one fails, cancel the member's remaining reads."""
    try:
        return [f.result() for f in futures]
    except Exception:
        for f in futures:
            f.cancel()
        raise


def store_member(repo, row, parts):
    """Write one member's references as a single commit, replacing any stored before.

    Each file is its own group: files cannot be joined into one array when their
    length is not a multiple of the time chunk. open_member() joins them.
    """
    session = repo.writable_session("main")
    path = group_path(row)
    root = zarr.open_group(session.store, mode="a")
    if path in root:
        del root[path]
    for n, part in enumerate(parts):
        part.vz.to_icechunk(session.store, group=f"{path}/part{n:04d}")
    group = zarr.open_group(session.store, path=path, mode="a")
    group.attrs.update({
        "dataset_id": row.dataset_id, "n_files": len(parts),
        "hosts": sorted({part.attrs["source_host"] for part in parts}),
        "icechunk": icechunk.__version__, "virtualizarr": virtualizarr.__version__,
    })
    session.commit(f"add {row.dataset_id}")


def open_member(repo, row, variable, units):
    """Open one member lazily as (time, lat, lon), lon in 0-360, on a no-leap monthly axis."""
    store = repo.readonly_session("main").store
    path = group_path(row)
    n_files = zarr.open_group(store, path=path, mode="r").attrs["n_files"]
    parts = []
    for n in range(n_files):
        ds = xr.open_zarr(store, group=f"{path}/part{n:04d}", consolidated=False,
                          zarr_format=3, decode_times=TIME_DECODER)
        ds = standardize_lonlat(ds)
        if not {"lat", "lon"} <= set(ds[variable].dims):
            raise ValueError(f"not on a regular lat/lon grid: {ds[variable].dims}")
        if ds[variable].attrs.get("units") != units:
            raise ValueError(f"units {ds[variable].attrs.get('units')}, expected {units}")
        # A month labeled by its end date would shift by one month in the conversion below
        for name in TIME_BOUNDS:
            if name in ds:
                start = ds[name].isel({ds[name].dims[-1]: 0})
                if not (start.dt.month == ds.time.dt.month).all():
                    raise ValueError("time labels fall outside the month of the time bounds")
        da = convert_to_cftime_no_leap(ds)[variable].reset_coords(drop=True)
        if parts:
            # Files can encode the same grid with tiny rounding differences
            for c in ("lat", "lon"):
                if not np.allclose(da[c], parts[0][c], atol=1e-3):
                    raise ValueError(f"{c} differs between files")
            da = da.assign_coords(lat=parts[0].lat, lon=parts[0].lon)
        parts.append(da)
    da = xr.concat(parts, dim="time", join="exact").sortby("time")
    if da.lon.min() < 0:
        da = da.assign_coords(lon=da.lon % 360).sortby("lon")
    return da


def months_contiguous(da):
    """True if the time axis has every month exactly once, in order."""
    month = da.time.dt.year * 12 + da.time.dt.month
    return bool((month.diff("time") == 1).all())


@contextmanager
def time_limit(seconds):
    """Raise TimeoutError if the block runs too long (main thread only)."""
    def stop(signum, frame):
        raise TimeoutError(f"no result after {seconds} s")
    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


# --- Driver ----------------------------------------------------------------

class BadData(Exception):
    """Published data are incomplete; the member is dropped."""


def member_path(outdir, row, prefix):
    return outdir / "members" / (
        f"{prefix}_{row.institution_id}_{row.source_id}_{row.experiment_id}_"
        f"{row.member_id}_{row.grid_label}_{row.version}.nc"
    )


def write_atomic(ds, path):
    tmp = path.with_suffix(".tmp")
    ds.to_netcdf(tmp, engine="h5netcdf", encoding={v: {"zlib": True} for v in ds.data_vars if ds[v].ndim})
    tmp.rename(path)


def time_segments(da):
    """Split da in time into pieces of at most SEGMENT_CHUNKS whole chunks.

    Whole chunks, so that no chunk is transferred for two segments. The time axis
    must be complete and in order (months_contiguous).
    """
    stops = np.cumsum(da.chunksizes["time"])
    first, last = da.time.values[stops - da.chunksizes["time"]], da.time.values[stops - 1]
    return [da.sel(time=slice(first[n], last[min(n + SEGMENT_CHUNKS, len(stops)) - 1]))
            for n in range(0, len(stops), SEGMENT_CHUNKS)]


def reduce_segment(segment, limit, reduce):
    """Stream and reduce one segment, retrying if the read fails or stalls.

    Each attempt has its own threads: a stalled read keeps its thread after the time
    limit, and in a shared pool it would block the next attempt.
    """
    for attempt in range(ATTEMPTS):
        pool = ThreadPoolExecutor(dask.config.get("num_workers"))
        try:
            with dask.config.set(pool=pool), time_limit(limit):
                return reduce(segment)
        except Exception:
            if attempt == ATTEMPTS - 1:
                raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        time.sleep(10 * 2**attempt)


def compute_member(repo, row, path, limit, variable, units, reduce):
    """Stream one member, reduce it to a Dataset of time series and save it.

    The member is read in time segments, so a lost connection repeats one segment,
    not the whole member. reduce must treat each month independently.
    """
    da = open_member(repo, row, variable, units)
    if not months_contiguous(da):
        raise BadData("missing or repeated months")
    parts = [reduce_segment(segment, limit, reduce) for segment in time_segments(da)]
    ds = xr.concat(parts, dim="time", data_vars="minimal", coords="minimal",
                   compat="override", join="exact")
    if not ds.indexes["time"].equals(da.indexes["time"]):
        raise ValueError("segments do not add up to the full time axis")
    if any(ds[v].isnull().any() for v in ds.data_vars):
        raise BadData("missing values")
    write_atomic(ds, path)


def compute_from_replicas(repo, row, pool, variable, compute):
    """Run compute(); if the data cannot be read, retry with references to other servers.

    The stored references name one server per file. New references replace them only
    after every header has been read from the other server.
    """
    try:
        return compute()
    except (BadData, ValueError):  # a problem with the data, not with the server
        raise
    except Exception as err:
        error = err
    group = zarr.open_group(repo.readonly_session("main").store, path=group_path(row), mode="r")
    used = set(group.attrs.get("hosts", []))  # not recorded before 2026-12-25: try every server
    hosts = dict.fromkeys(host(u) for urls in row.files.values() for u in urls)
    if len(hosts) == 1:
        raise error
    for name in hosts:
        if name in used:
            continue
        print(f"  {row.member_id} read failed ({type(error).__name__}); trying {name}", flush=True)
        files = {f: [u for u in urls if host(u) == name] or urls for f, urls in row.files.items()}
        try:
            replica = row._replace(files=files)
            store_member(repo, replica, collect_headers(submit_headers(pool, replica, variable)))
            return compute()
        except (BadData, ValueError):
            raise
        except Exception as err:
            error = err
    raise error


def members_to_combine(rows, old, outdir, prefix):
    """Rows to combine, in member order: each member's current version if it is saved.

    A member of the existing file (old) whose current version is not saved keeps the
    version it has there. Members no longer in the catalogs (not in rows) are left out.
    """
    combine = []
    for r in sorted(rows, key=lambda r: member_key(r.member_id)):
        if not is_saved(r, outdir, prefix) and old is not None and r.member_id in old.member_id:
            m = old.sel(member_id=r.member_id)
            r = r._replace(**{name: m[name].item() for name in (
                "grid_label", "version", "dataset_id", "parent_experiment_id", "parent_member_id")})
            print(f"  {r.member_id} WARNING: current version not saved, keeping {r.dataset_id}")
            combine.append(r)
        elif is_saved(r, outdir, prefix):
            combine.append(r)
    return combine


def assemble(rows, outdir, prefix):
    """Combine saved members of one model/experiment. True if rewritten, None if empty.

    Rewritten if the datasets changed or a member was saved after the combined file.
    """
    r0 = rows[0]
    path = outdir / f"{prefix}_{r0.institution_id}_{r0.source_id}_{r0.experiment_id}.nc"
    old = None
    if path.exists():
        with xr.open_dataset(path, decode_times=False) as ds:
            old = ds[["dataset_id", "grid_label", "version", "parent_experiment_id",
                      "parent_member_id"]].load()
    rows = members_to_combine(rows, old, outdir, prefix)
    if not rows:
        return None
    ids = [r.dataset_id for r in rows]
    if lost := [r.member_id for r in rows if not is_saved(r, outdir, prefix)]:
        print(f"  WARNING: {path.name} not updated, no saved member file for {' '.join(lost)}")
        return False
    if old is not None:
        written = path.stat().st_mtime_ns
        newer = any(member_path(outdir, r, prefix).stat().st_mtime_ns > written for r in rows)
        if old.dataset_id.values.tolist() == ids and not newer:
            return False
        withdrawn = set(old.member_id.values.tolist()) - {r.member_id for r in rows}
        if withdrawn:
            print(f"  Removed, no longer in the catalogs: {' '.join(sorted(withdrawn, key=member_key))}")
    members = [xr.load_dataset(member_path(outdir, r, prefix), decode_times=TIME_DECODER) for r in rows]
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


def requested(rows, args):
    """Apply --member and --max-members to one model/experiment, in numerical order."""
    rows = sorted(rows, key=lambda r: member_key(r.member_id))
    return [r for r in rows if not args.member or r.member_id in args.member][:args.max_members]


def is_saved(row, outdir, prefix):
    return member_path(outdir, row, prefix).exists()


def stale_ids(current, outdir, prefix):
    """Dataset IDs in the combined files that are no longer current in the catalogs."""
    ids, stale = set(current["dataset_id"]), []
    for path in sorted(outdir.glob(f"{prefix}_*.nc")):
        with xr.open_dataset(path, decode_times=False) as ds:
            stale += [i for i in ds.dataset_id.values.tolist() if i not in ids]
    return stale


def changed_file_counts(current, store_dir):
    """(dataset ID, files stored, files in the catalogs) where the two numbers differ."""
    storage = icechunk.local_filesystem_storage(str(store_dir))
    if not (store_dir.exists() and icechunk.Repository.exists(storage)):
        return []
    repo = icechunk.Repository.open(storage)
    stored = stored_paths(repo, current)
    store = repo.readonly_session("main").store
    counts = [(r.dataset_id, zarr.open_group(store, path=group_path(r), mode="r").attrs["n_files"],
               len(r.files)) for r in current.itertuples() if group_path(r) in stored]
    return [c for c in counts if c[1] != c[2]]


def print_members(rows):
    """List members and catalog file sizes by model and experiment, with a total."""
    groups = {}
    for r in rows:
        groups.setdefault((r.institution_id, r.source_id, r.experiment_id), []).append(r)
    for key, members in groups.items():
        print(f"  {' '.join(key)}: {' '.join(r.member_id for r in members)} "
              f"({np.nansum([r.gigabytes for r in members]):.1f} GB)")
    sizes = [r.gigabytes for r in rows]
    unknown = int(np.isnan(sizes).sum())
    print(f"  Total: {len(rows)} members, {np.nansum(sizes):.1f} GB"
          + (f", plus {unknown} members of unknown size" if unknown else ""))


def print_saved_changes(stale, changed):
    """List the results of stale_ids and changed_file_counts."""
    print("\nIn the output files but no longer current (withdrawn or replaced):")
    for dataset_id in stale:
        print(f"  {dataset_id}")
    print(f"  Total: {len(stale)}")
    print("\nFile count changed under the same version (to update, delete the member's file in members/ and rerun):")
    for dataset_id, n_stored, n_catalog in changed:
        print(f"  {dataset_id}: {n_stored} stored, {n_catalog} in the catalogs")
    print(f"  Total: {len(changed)}")


def report(available, current, args, prefix):
    """Print what a run would compute, and saved data that changed in the catalogs.

    Writes nothing: neither the output directory nor the store is modified.
    available is current restricted by --source and --experiment.
    """
    print("\nTo compute (whole files; retries and repeated reads not counted):")
    todo = []
    for _, group in available.groupby(["institution_id", "source_id", "experiment_id"]):
        todo += [r for r in requested(group.itertuples(), args)
                 if not is_saved(r, args.outdir, prefix)]
    print_members(todo)
    print_saved_changes(stale_ids(current, args.outdir, prefix),
                        changed_file_counts(current, args.store))


def run(script, doc, prefix, variable, branded_name, units, reduce, default_dir):
    """Command-line driver shared by the CMIP7 scripts; returns the exit code.

    reduce maps one member's lazy (time, lat, lon) field to a computed Dataset of
    time series; it is called on one time segment at a time, so each month must be
    treated independently. Files are named {prefix}_{institution}_{source}_{experiment}.nc.
    """
    parser = argparse.ArgumentParser(description=doc)
    parser.add_argument("--source", nargs="+", help="Restrict to these source_ids")
    parser.add_argument("--experiment", nargs="+", choices=EXPERIMENTS, default=EXPERIMENTS)
    parser.add_argument("--member", nargs="+", help="Restrict to these member_ids")
    parser.add_argument("--max-members", type=int, help="First N members per experiment (pilot)")
    parser.add_argument("--connections", type=int, default=8, help="Chunks read at once; also limits header reads (at most 4)")
    parser.add_argument("--time-limit", type=int, default=900, help="Seconds per attempt to read a segment")
    parser.add_argument("--outdir", type=Path, default=default_dir)
    parser.add_argument("--store", type=Path, default=STORE_DIR)
    parser.add_argument("--dry-run", action="store_true",
                        help="List new, withdrawn and changed data; download and write nothing")
    args = parser.parse_args()
    dask.config.set(scheduler="threads", num_workers=args.connections)

    df = search_catalogs(branded_name)
    df = select_grid(df[df["experiment_id"].isin(EXPERIMENTS)])
    available = df[df["experiment_id"].isin(args.experiment)]
    if args.source:
        unknown = set(args.source) - set(available["source_id"])
        if unknown:
            parser.error(f"no data for source_id: {', '.join(sorted(unknown))}")
        available = available[available["source_id"].isin(args.source)]
    print(f"Models: {available['source_id'].nunique()}, datasets: {len(available)}", flush=True)
    if args.dry_run:
        report(available, df, args, prefix)
        return 0
    (args.outdir / "members").mkdir(parents=True, exist_ok=True)
    repo = open_repository(available, args.store)
    # References with an outdated number of files are read again if the member is computed
    changed = {dataset_id for dataset_id, _, _ in changed_file_counts(available, args.store)}
    stored = stored_paths(repo, available[~available["dataset_id"].isin(changed)])

    dropped, failed, empty = [], [], []
    n_written = n_existed = n_members = 0
    for key, group in available.groupby(["institution_id", "source_id", "experiment_id"]):
        rows = sorted(group.itertuples(), key=lambda r: member_key(r.member_id))
        wanted = requested(rows, args)
        todo = [r for r in wanted if not member_path(args.outdir, r, prefix).exists()]
        print(f"\n{' '.join(key)}: {len(rows)} available, {len(wanted)} requested, "
              f"{len(todo)} to compute", flush=True)
        with header_pool(args.connections) as pool:
            references = {r.member_id: submit_headers(pool, r, variable)
                          for r in todo if group_path(r) not in stored}
            for r in todo:
                start = time.time()
                try:
                    if r.member_id in references:
                        # Commits stay in this thread: local stores do not support concurrent ones
                        store_member(repo, r, collect_headers(references[r.member_id]))
                    compute_from_replicas(repo, r, pool, variable, lambda: compute_member(
                        repo, r, member_path(args.outdir, r, prefix),
                        args.time_limit, variable, units, reduce))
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
        status = assemble(rows, args.outdir, prefix)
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
    if args.outdir.resolve() == default_dir.resolve():
        label = script + (f" --max-members {args.max_members}" if args.max_members else "")
        append_run_summary(label + (f" ({len(failed)} failed)" if failed else ""),
                           n_written, n_existed, dropped, empty)
    return 1 if failed else 0
