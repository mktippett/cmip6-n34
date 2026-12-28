# Spec: cmip7_n34.py (with cmip7_utils.py)

## 1. Purpose

Extract the Niño 3.4 index, the area-averaged surface temperature (`ts`) over
5°S-5°N, 170°W-120°W, from CMIP7 monthly output on ESGF. The definition is the one
used for CMIP6 (`specs/cmip6_n34.md`). Global data are streamed through a local
virtual Zarr store and are not saved. The steps other than the average itself are in
`cmip7_utils.run`, which `cmip7_n34r.py` and `cmip7_ar6.py` also use.

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| ESGF STAC catalogs `discovery.east.esgf.io`, `discovery.west.esgf.io`, collection `CMIP7` | `cmip7:institution_id`, `source_id`, `experiment_id`, `variant_label`, `grid_label`, `parent_*`; `version`, `latest`, `retracted`; asset URLs | `variable_branded_name == ts_tavg-u-hxy-u`, `frequency == mon`, `region == glb`; current, unretracted versions; experiments in `EXPERIMENTS` |
| NetCDF files on ESGF data nodes (HTTPS) | `ts(time, lat, lon)`, K; time bounds | Read by byte range through the store |
| CLI | `--source`, `--experiment`, `--member`, `--max-members` | Optional restrictions |
| CLI | `--connections`, `--time-limit` | Read settings; see section 5 |
| CLI | `--dry-run` | Report only; see sections 4 and 6 |

Environment: `cmip7-arco` (`environment-cmip7.yml`).

## 3. Outputs

| File | Contents | Format |
|---|---|---|
| `cmip7_n34_data/n34_{institution_id}_{source_id}_{experiment_id}.nc` | `n34(member_id, time)`, K. Per-member coordinates: `parent_experiment_id`, `parent_member_id`, `grid_label`, `version`, `dataset_id`. Scalars: `experiment_id`, `source_id`, `institution_id` | NetCDF, zlib |
| `cmip7_n34_data/members/*.nc` | One member each; the checkpoint for restarts | NetCDF, zlib |
| `cmip7_refs.icechunk/` | References only: `{source}/{experiment}/{member}/{branded name}/{grid}/v{version}/part{NNNN}` | Icechunk, format v2 |
| `NOTES.md` | Run summary (default output directory only) | markdown |

## 4. Algorithm

1. Search both catalogs and merge by dataset ID. Stop if either fails or returns no datasets after 3 attempts, or if one returns fewer than `MIN_CATALOG_RATIO` times as many datasets as the other.
2. Remove a dataset if either catalog marks it retracted or not latest; keep the highest version.
3. Remove the grids in `UNSTRUCTURED_GRIDS`, then keep one grid per model: the one with the most datasets over `EXPERIMENTS` (ties: first label alphabetically). Print a warning listing any members published only on a grid that is not kept.
4. For each model and experiment, process members that have no checkpoint file, in numerical order:
   1. Read each file's header with VirtualiZarr and store the chunk references, one group per file, one commit per member. `time`, its bounds, `lat` and `lon` are stored as real values. Up to `HEADER_PROCESSES` files are read at once, in separate processes, and the coordinates are taken from header blocks already in memory when possible (`HeaderStore`). If one file fails, the member's remaining header reads are canceled.
   2. Open the groups lazily. Require a regular lat/lon grid, units of K, time labels in the same month as the start of their time bounds, and equal coordinates across files (within 1e-3°).
   3. Replace dates by no-leap dates on day 15 of the same month, concatenate the files in time, and convert longitude to 0-360° if needed.
   4. Drop the member if any month is missing or repeated.
   5. Split the record into segments of at most `SEGMENT_CHUNKS` whole time chunks. Stream and reduce each one, retrying only the segment that failed, then concatenate. Each attempt uses new threads. If a segment still fails and the catalogs list other servers for the files, read the headers from the next server, replace the stored references and compute the member again. The average is `n34_average` (from `cmip6_utils.py`): mean over 190-240°E, 5°S-5°N with weights cos(latitude).
   6. Drop the member if any value is NaN. A missing cell in the box makes that month NaN (`skipna=False`). Otherwise save the checkpoint.
5. Combine the members that are current in the catalog into the model/experiment file:
   1. Use each member's current version if it has a checkpoint. If it does not, but the existing combined file has the member, keep the version that is there and print a warning.
   2. Leave out members that are no longer in the catalogs, and print their names.
   3. Rewrite the file only if its list of dataset IDs changed or a checkpoint is newer than the file. If the checkpoint of a kept version is missing, leave the file as it is and print a warning.

With `--dry-run`, the script stops after step 3 and prints three lists, writing nothing: members a run would compute, with catalog file sizes; dataset IDs in the combined files that are no longer current; and datasets whose number of files differs from the stored references under the same version.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| Niño 3.4 box, weighting, calendar | as in `cmip6_n34.py` | Comparable with the CMIP6 index |
| `BRANDED_NAME` | `ts_tavg-u-hxy-u` | CMIP7 equivalent of `Amon.ts`. `variable_id == ts` alone also matches sea-ice-only (`-si`) and ice-sheet (`-is`) versions |
| `EXPERIMENTS` | `historical`, `piControl`, `1pctCO2`, `abrupt-4xCO2`, `scen7-h`, `scen7-m`, `scen7-vl` | Concentration-driven runs, the closest to the CMIP6 set. Not included: `scen7-hl` (see Open items), the scenario extensions, and `vl-cf` and `SSP2-com-CMIP7` (FGOALS models; design not checked) |
| Model requirement | none | CMIP7 is still being published; the CMIP6 all-experiments rule would exclude most models |
| `UNSTRUCTURED_GRIDS` | (`IPSL-CM7A`, `g243`) | `g243` has a single `cell` dimension; the same run is also published on `g245`, a regular 135 × 270 grid. The tie rule alone would pick `g243` |
| Coordinate tolerance | 1e-3° | Allows rounding differences between files, far below any grid spacing |
| `--connections` | 8; use 1 for GFDL-ESM4p5 | Engineering choice to limit load on the data nodes. Also caps the files whose headers are read at once. See the GFDL entry in section 6 |
| `HEADER_PROCESSES` | 4 | Engineering choice. Processes, because threads gained little (2.0 to 1.5 s per file on the CEDA server), probably because h5py runs one call at a time. With block reuse (3 requests per file instead of 11), 4 processes took 2.3 s per file on the DKRZ server and 0.3 s on CEDA, against 15-22 s and 2 s before (small samples, 2026-12-23) |
| `--time-limit` | 900 s per attempt, 3 attempts per segment | Engineering choice so that a stalled server cannot block a run |
| `SEGMENT_CHUNKS` | 40 | Engineering choice: short enough that a lost connection repeats little, long enough to keep 8 connections busy. Whole chunks, so none is transferred for two segments |
| `MIN_CATALOG_RATIO` | 0.9 | Engineering choice, to stop on a partial catalog answer. The two catalogs listed equal numbers of datasets for `ts` (1,084 each) on 2026-12-25 |
| Pinned package versions | `environment-cmip7.yml` | Versions tested 2026-12-19; Icechunk's interface differs between 2.0.6 and 2.5.0 |

## 6. Edge Cases & Error Handling

- **One group per file.** Files cannot be joined into one virtual array unless each file's length is a multiple of its time chunk (e.g. 612 months in chunks of 16). `open_member` joins them.
- **Network volume.** Tested files have chunks covering the whole globe, so the Niño 3.4 box costs almost the full file in transfer. Recomputing streams it again.
- **No checksum.** Byte-range reads cannot use the catalog's whole-file checksums. Icechunk records when the references were made, to detect files changed later.
- **Dropped vs. failed.** Dropped = incomplete published data. Failed = network or format problem; the exit code is 1. Both are retried on the next run.
- **`--dry-run` does not contact the data servers.** It also lists members whose server is down or whose grid cannot be used. `--source`, `--experiment`, `--member` and `--max-members` restrict only the first list; the other two always cover all models.
- **Files added under the same version** are not picked up by a rerun alone, because the saved member is reused. `--dry-run` reports them. To update, delete the member's file in `members/` and rerun: references with an outdated number of files are read again, and the combined file is rewritten.
- **Other servers.** On 2026-12-25 the catalogs listed a second server only for some ACCESS-ESM1-6 `ts` files; `tas` and `pr` were not checked. Errors in the data themselves (`ValueError`, incomplete data) do not trigger a change of server. The servers used are stored with the references (`hosts`); for references made before 2026-12-25 every listed server is tried.
- **Missing cells in `ts`.** Members saved before 2026-12-25 were averaged with missing cells skipped. All 308 were recomputed that day with `skipna=False` (`cmip7_n34r.py`, temporary `--outdir`): none had a missing cell in the Niño 3.4 box or the tropical ocean, and every series was identical to the saved `n34` and `n34r` member files.
- **Reductions must treat months independently**, because they are applied one time segment at a time.
- **GFDL limits request rates.** Its server returned 503 errors after about 95 requests in quick succession, with 8 and with 2 connections (2026-12-19). GFDL-ESM4p5 has many small files, so it exceeds this. `--connections 1` completed both runs. The setting is not automatic: run GFDL-ESM4p5 separately.
- **Do not join runs by `parent_member_id` alone.** It is copied from the catalog, and some values are doubtful (2026-12-19): UKESM1-3-LL scenarios r1, r3 and r4 name `f1` historical runs that are not published (the published ones are `f2`), and FGOALS-g3-5 scenarios r1 to r6 all name r1i1p1f1 (r7 to r12 name their own number). In the pilot, matching by realization number gave small steps at the join (UKESM1-3-LL at most 0.23 K, against 0.8-3.3 K from other members). For FGOALS-g3-5 r1 the index alone does not settle the parent. `member_id` cannot be matched exactly either, because the `f` index can change.
- **Historical runs can end after 2021-12.** UKESM1-3-LL r4i1p1f2 ends 2022-02 and CAS-ESM2-1-CSM r1 ends 2022-11 (an incomplete year). The output keeps every published month; select `time` up to 2021-12 before joining a scenario.
- **Members of different length** are padded with NaN in the combined file; use `dropna("time")` per member.
- **New versions** get a new checkpoint and group. The old checkpoint stays in the combined file until the new one is saved (section 4, step 5); after that it remains on disk but is not used.
- **One process at a time.** A local Icechunk store does not support concurrent commits.
- **`pangeo-2025` cannot read the store.** Its xarray (2025.3.1) fails on Zarr v3 `_FillValue` attributes with its zarr (3.2.1).

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-19 | Initial version | Spec created |
| 2026-12-19 | `UNSTRUCTURED_GRIDS` excluded in `select_grid`; longer error messages | Sections 4-6; GFDL request limit, historical end dates and parent labels from the full run |
| 2026-12-19 | Download, retry, checkpoint and assembly code moved to `cmip7_utils.run`; `cmip7_n34.py` keeps only the average. No change in method: output identical for r1 of 3 models, `historical` and `scen7-h` | Section 1; CanESM6-0-MR open item |
| 2026-12-22 | Members are read in time segments and only a failed segment is retried (`time_segments`, `reduce_segment`). Output identical for 6 saved members (6 models, all 4 outputs), including with failures injected | Sections 4-6; status after the update run |
| 2026-12-23 | `--dry-run` added (`report`, `requested`, `download_size`). No change in method | Sections 2, 4 and 6; open items |
| 2026-12-23 | Faster header reads: `HeaderStore`, `read_header`, `header_pool`, `submit_headers` and `collect_headers` replace `build_references`. References, metadata and coordinates identical for one file from each of 14 models; output identical for 4 saved members (`n34`, `n34r`, AR6 `pr`). In `NOTES.md`, the 2026-12-23 runs from AWI `tas` onward used this code before it was committed | Sections 4 and 5; status |
| 2026-12-25 | `report` split into `is_saved`, `stale_ids`, `changed_file_counts`, `print_members` and `print_saved_changes`, shared with `check_cmip7.py`. `--dry-run` output identical, also on altered input | See `specs/check_cmip7.md` |
| 2026-12-25 | Fixes after a code review: replaced members kept until recomputed and recomputed members combined (`members_to_combine`, `assemble`); partial catalog answers stop the run; new threads for each read attempt; other servers tried (`compute_from_replicas`); outdated references read again; missing cells drop the member; warning for members on unused grids. Tested with synthetic data and local servers; output identical for CanESM5-1 `historical` r1 (all 4 outputs) | Sections 4-6; open items |

## Open items

- **Status (2026-12-27).** 311 members, 14 models, 58 files: every current dataset in `EXPERIMENTS` except UKCM2a-0-HH. MRI-ESM3-4 `historical` r4 was added on 2026-12-24. MRI-ESM3-4 `piControl` r1 (1850-01 to 2400-12) was the only new run in the check on 2026-12-26 and was added that day, computed from downloaded copies (see the item on downloaded copies below). MRI-ESM3-4 `1pctCO2` r1 (1950-01 to 2100-12) and `abrupt-4xCO2` r1 (1950-01 to 2250-12) were added the same way on 2026-12-27. QC flags only the CanESM6-0-MR joins below and the late end of UKESM1-3-LL r4 (section 6).
- **Withdrawn runs.** If all members of a model/experiment are retracted, its old combined file stays on disk. `--dry-run` reports them. Decide whether a run should remove such files.
- **TODO: decide whether to process UKCM2a-0-HH.** A run without `--source` would start it. The constraint is transfer, not disk: files are streamed nearly whole even for the Niño 3.4 box (section 6; this model's own chunk layout has not been checked). Catalog file sizes on 2026-12-23, 10 runs per variable:

  | Output | Reads | GB |
  |---|---|---|
  | `n34` | `ts` | 36.6 |
  | `n34r` | `ts` again | 36.6 |
  | AR6 `tas` | `tas` | 34.9 |
  | AR6 `pr` | `pr` | 62.1 |
  | Total | | 170 |

  `ts` for all other models together is about 46 GB. Rough time for everything: 3-8 hours, assuming the 6-16 MB/s seen for UKCM2-0-LL. Ways to reduce it: (1) compute `n34` and `n34r` in one pass, which saves 36.6 GB but needs a code change; (2) only `historical` and the scenarios, 7 runs and about 22 GB of `ts` per pass; (3) postpone `pr`. For ENSO alone, (1) and (2) together need about 22 GB.
- **Decide whether to lengthen the retry waits.** `reduce_segment` makes 3 attempts and waits only 10 s and 20 s between them, so a server outage of a few minutes fails the whole member. MRI-ESM3-4 `historical` r4 (`esgf-node.ornl.gov`, the only listed source) failed this way on 2026-12-23 and 2026-12-24 (502, 503 and timeouts), including with `--connections 1`; the same command succeeded later on 2026-12-24, in 35-44 s per output. Direct reads of all 104 `ts` chunks with the same HTTP library also succeeded shortly before, so the client is not blocked; intermittent server outages are the likely cause, not confirmed. Proposed: waits of about 30 s, 1, 2 and 4 minutes, at the cost of several more minutes before an unreadable member fails. On 2026-12-25 the same server failed again: r1, r3 and r4 failed in three passes over about 40 minutes, then all succeeded about 30 minutes later. The proposed waits might not have covered that outage, so also consider leaving the waits as they are and rerunning failed members later. On 2026-12-26 it failed for hours: MRI-ESM3-4 `piControl` r1 failed in 10 runs between 08:00 and 11:36 (502, 503, dropped connections, timeouts), while short test reads right after the last failure succeeded, so longer waits alone might not have been enough. On 2026-12-27 one run of each script failed for MRI-ESM3-4 `1pctCO2` and `abrupt-4xCO2` (20:49 to 20:58), and downloads kept failing or dropping until about 23:00. Until then, rerun later or use downloaded copies (next item).
- **Decide whether to add an option to read downloaded copies.** MRI-ESM3-4 `piControl` r1 was computed this way for all four outputs on 2026-12-26: the files were downloaded (`pr` needed `curl -C -`, which resumes after each dropped connection), checked against the SHA-256 in the catalog (`file:checksum`, after the prefix `1220`), and read by a temporary wrapper, not saved in the repo, that replaced only the reads in `open_member`. All other steps were unchanged. For MRI-ESM3-4 `historical` r4, `n34` and `n34r` computed this way were identical to the saved files. MRI-ESM3-4 `1pctCO2` and `abrupt-4xCO2` r1 needed the same method on 2026-12-27 (six files, 1.6 GB, a little over two hours with resumed downloads). That wrapper also skipped the header reads from the server, so the reference store has no entries for these two runs: `--dry-run` and `check_cmip7.py` cannot report a changed file count for them (new versions and withdrawals are still reported). Decide whether to add the references once the server is stable. A permanent option (for example `--local-dir`) should include the checksum test.
- **`scen7-hl` is not in `EXPERIMENTS`.** On 2026-12-25 it had 10 members of ACCESS-ESM1-6 and 5 of ICON-XPP-1-1. Decide whether to add it; `vl-cf` and `SSP2-com-CMIP7` (FGOALS models) first need a check of what they are. ICON-XPP-1-1 also has 5 members each of the extensions `scen7-h-ext`, `scen7-hl-ext`, `scen7-m-ext` and `scen7-vl-ext`; include them in the decision. MRI-ESM3-4 r1 has `scen7-vl-ext` (`tas` and `pr` appeared on 2026-12-27, `ts` on 2026-12-28) and `scen7-h-ext` (all three variables, 2026-12-28).
- **CanESM6-0-MR r1i1p1f1 scenario joins.** The December 2021 to January 2022 step is 1.24-1.32 K in the three scenarios, above that historical run's largest December-to-January change (1.11 K). For `scen7-h`, the tropical mean changes by only -0.08 K at the join, so the step is not a tropics-wide offset, and the relative index keeps it (1.33 K). The cause is not established. Decide whether to accept the member or exclude it from joined series.

## Verification Snippet

Run `python qc_cmip7_n34.py` for the full checks (range, variance, missing months, historical-to-scenario join). Smoke test:

```python
import xarray as xr
from pathlib import Path

files = sorted(Path("cmip7_n34_data").glob("n34_*.nc"))
assert files, "no output files"
for f in files:
    ds = xr.open_dataset(f, decode_times=xr.coders.CFDatetimeCoder(use_cftime=True))
    assert set(ds.n34.dims) == {"member_id", "time"}
    assert bool(ds.n34.notnull().any("time").all()), f"{f.name}: empty member"
    assert 250 < float(ds.n34.min()) and float(ds.n34.max()) < 315, f.name
print(f"OK: {len(files)} files")
```
