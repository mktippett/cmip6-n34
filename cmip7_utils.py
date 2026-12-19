"""Shared utilities for CMIP7 scripts: ESGF catalog search and a virtual Zarr store.

The store (Icechunk) holds only references to byte ranges in the NetCDF files on the
ESGF servers. Nothing global is saved locally; data are streamed when computed.
Run in the cmip7-arco environment (environment-cmip7.yml).
"""

import re
import signal
import time
from contextlib import contextmanager
from pathlib import Path

import icechunk
import numpy as np
import pandas as pd
import virtualizarr
import xarray as xr
import zarr
from obspec_utils.registry import ObjectStoreRegistry
from obstore.store import from_url
from pystac_client import Client
from virtualizarr.parsers import HDFParser

from cmip6_utils import convert_to_cftime_no_leap, standardize_lonlat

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


# --- Catalog ---------------------------------------------------------------

def member_key(member_id):
    """Sort key for variant labels, so that r2 precedes r10."""
    return tuple(int(n) for n in re.findall(r"\d+", member_id))


def search_catalogs(branded_name, frequency="mon", region="glb", attempts=3):
    """Return one row per current dataset found in the East or West catalog.

    Both catalogs must answer: they are not identical, so a partial search could
    silently remove members from the output.
    """
    query = {"variable_branded_name": branded_name, "frequency": frequency, "region": region}
    cql = {"op": "and", "args": [
        {"op": "=", "args": [{"property": f"properties.cmip7:{k}"}, v]} for k, v in query.items()
    ]}
    found = {}
    for url in STAC_URLS:
        for attempt in range(attempts):
            try:
                items = list(Client.open(url, timeout=90).search(
                    collections=["CMIP7"], filter=cql, filter_lang="cql2-json",
                    method="POST", limit=200,
                ).items_as_dicts())
                break
            except Exception as err:
                if attempt == attempts - 1:
                    raise RuntimeError(f"Catalog search failed: {url}") from err
                time.sleep(5 * 2**attempt)
        print(f"{url}: {len(items)} datasets")
        for item in items:
            found.setdefault(item["id"], []).append(item)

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


# Grids without lat/lon dimensions, where the same data are also published on a regular grid
UNSTRUCTURED_GRIDS = {("IPSL-CM7A", "g243")}


def select_grid(df):
    """Keep one regular grid per model: the one with the most datasets (ties: first label)."""
    unstructured = pd.MultiIndex.from_frame(df[["source_id", "grid_label"]]).isin(UNSTRUCTURED_GRIDS)
    df = df[~unstructured]
    counts = (
        df.groupby(["institution_id", "source_id", "grid_label"]).size().reset_index(name="n")
        .sort_values(["n", "grid_label"], ascending=[False, True])
    )
    best = counts.drop_duplicates(["institution_id", "source_id"]).drop(columns="n")
    return df.merge(best, on=["institution_id", "source_id", "grid_label"])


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


def build_references(row, variable):
    """Read the file headers of one member; return one virtual dataset per file."""
    parts = []
    for name, urls in sorted(row.files.items()):
        errors = []
        for url in urls * 2:  # each replica, then once more
            try:
                registry = ObjectStoreRegistry({host(url).rstrip("/"): from_url(host(url))})
                vds = virtualizarr.open_virtual_dataset(
                    url, registry=registry, parser=HDFParser(),
                    loadable_variables=COORDS + TIME_BOUNDS,
                )
                break
            except Exception as err:
                errors.append(f"{type(err).__name__}: {str(err)[:150]}")
                time.sleep(5)
        else:
            raise OSError(f"{name}: {errors[-1]}")
        parts.append(vds[[variable] + [b for b in TIME_BOUNDS if b in vds.variables]])
    return parts


def store_member(repo, row, parts):
    """Write one member's references as a single commit.

    Each file is its own group: files cannot be joined into one array when their
    length is not a multiple of the time chunk. open_member() joins them.
    """
    session = repo.writable_session("main")
    path = group_path(row)
    for n, part in enumerate(parts):
        part.vz.to_icechunk(session.store, group=f"{path}/part{n:04d}")
    group = zarr.open_group(session.store, path=path, mode="a")
    group.attrs.update({
        "dataset_id": row.dataset_id, "n_files": len(parts),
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
