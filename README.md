# CMIP6, CMIP7 and CESM2-LE Niño 3.4 and AR6 Regional Averages

Three parallel pipelines compute the same diagnostics — the Niño 3.4 index and IPCC AR6 regional temperature averages (plus AR6 regional precipitation for CMIP6 and CMIP7) — from different model archives:

- **CMIP6 pipeline** (`cmip6_*.py`): multi-model archive on Google Cloud Storage, ~34 models × 8 experiments
- **CESM2-LE pipeline** (`lens2_*.py`): NCAR Large Ensemble (LENS2) on AWS S3, 100 members × 2 experiments, split into two 50-member forcing variants
- **CMIP7 pipeline** (`cmip7_*.py`): multi-model archive on ESGF, streamed through a virtual Zarr store

The CMIP6 and CESM2-LE pipelines compute:
- **Niño 3.4 index** — latitude-weighted mean of surface temperature over 190–240°E, 5°S–5°N
- **Relative Niño 3.4 index** — Niño 3.4 minus the tropical-mean (20°S–20°N, ocean-only) surface temperature, raw and unscaled (no climatology removed, no variance rescaling)
- **IPCC AR6 regional averages** — latitude-weighted means over all 58 AR6 WGI reference regions (46 land + 12 ocean)

---

## CMIP6 pipeline

Source: Pangeo CMIP6 catalog on Google Cloud (`gs://cmip6`), anonymous access.

Variables: `ts` (Amon) for Niño 3.4; `tas` and `pr` (Amon) for AR6 regions.

Models must provide all eight experiments: `historical`, `ssp126`, `ssp245`, `ssp370`, `ssp585`, `abrupt-4xCO2`, `piControl`, `1pctCO2`. NIMS-KMA excluded (time format incompatibility). `cmip6_utils.py` must be co-located with the download scripts.

### Usage

```bash
python cmip6_n34.py > run_n34.log 2>&1
python cmip6_n34r.py > run_n34r.log 2>&1
python cmip6_ar6.py > run_ar6.log 2>&1                    # tas (default)
python cmip6_ar6.py --variable pr > run_ar6_pr.log 2>&1   # precipitation
python cmip6_tas_global.py > run_tas_global.log 2>&1      # global-mean tas, from ar6_data/

# Restrict to one institution or model (restarts / testing)
python cmip6_n34.py --institution NCAR
python cmip6_n34r.py --institution NCAR
python cmip6_ar6.py --institution EC-Earth-Consortium --source EC-Earth3

python qc_n34.py                          # QC check on n34 files
python qc_n34r.py                         # QC check on n34r files
python qc_ar6.py ar6_data                 # QC check on any AR6 directory (also LENS2, CMIP7)
python qc_ar6.py ar6_data --recompute     # also recompute one month per member (CMIP6 only)
python test_ar6.py                        # validate AR6 output against ATLAS
python compare_outputs.py n34_data/ /tmp/ # diff two output directories (--tol sets the tolerance)
```

### Output

`n34_data/n34_{institution_id}_{source_id}_{experiment_id}.nc`
- `n34 (member_id, time)` — Niño 3.4 index, K

`n34r_data/n34r_{institution_id}_{source_id}_{experiment_id}.nc`
- `n34 (member_id, time)`, `trop (member_id, time)`, `n34r (member_id, time)` — all K, raw (no anomaly/climatology removed, no rescaling); `n34` here is identical to `n34_data/`'s `n34`; `trop` is the ocean-masked tropical-mean (20°S–20°N, all lon); `n34r = n34 − trop`

`ar6_data/ar6_{institution_id}_{source_id}_{experiment_id}.nc`
- `tas (member_id, time, region)` — 2 m temperature, K; `abbrevs` and `names` non-dim coords

`ar6_pr_data/ar6_pr_{institution_id}_{source_id}_{experiment_id}.nc`
- `pr (member_id, time, region)` — precipitation, kg m⁻² s⁻¹ (×86400 for mm/day); same coords
- MCM-UA-1-0 `1pctCO2` is excluded (units error in the published data); NorESM2-LM `ssp585` is included but carries an unresolved Pangeo erratum flag — see `specs/cmip6_ar6.md`

`tas_global_data/tas_global_{institution_id}_{source_id}_{experiment_id}.nc`
- `tas_global (member_id, time)` — global-mean 2 m temperature, K, rebuilt from the AR6 regional averages (within 0.0021 K of the direct mean)

`ar6_data/` files for EC-Earth3 and EC-Earth3-Veg made before 2026-12-20 are wrong and should be replaced; see `specs/cmip6_ar6.md`, section 6.

Members in one file can cover different periods; shorter records are padded with NaN.

Scalar coords on each file: `experiment_id`, `source_id`, `institution_id`.

---

## CESM2-LE (LENS2) pipeline

Source: AWS S3 `s3://ncar-cesm2-lens` (us-west-2, anonymous), Zarr format. Requires `s3fs` in the Python environment.

Two forcing variants in separate zarr stores, 50 members each:
- **`cmip6`** — standard CMIP6 biomass burning emissions (member IDs: `r*p1f1`)
- **`smbb`** — smoothed biomass burning, 11-yr running mean applied to 1990–2020 fluxes (member IDs: `r*p1f2`)

Two experiments: `historical` (1850–2014) and `ssp370` (2015–2100). ssp370 is the only available future scenario.

Variables: `TS` for Niño 3.4; `TREFHT` (2 m reference-height temperature) for AR6 regions.

`lens2_utils.py` must be co-located with the download scripts.

### Usage

```bash
python lens2_n34.py > run_lens2_n34.log 2>&1
python lens2_n34r.py > run_lens2_n34r.log 2>&1
python lens2_ar6.py > run_lens2_ar6.log 2>&1

# Restrict to one variant or experiment (restarts / testing)
python lens2_n34.py --variant cmip6 --experiment historical
python lens2_n34r.py --variant cmip6 --experiment historical
python lens2_ar6.py --variant smbb

python qc_lens2.py   # QC check on lens2 n34 files
python qc_lens2r.py  # QC check on lens2 n34r files
```

### Output

`lens2_n34_data/n34_CESM2-LE_{variant}_{experiment}.nc`
- `n34 (member_id, time)` — Niño 3.4 index, K; source variable `TS`

`lens2_n34r_data/n34r_CESM2-LE_{variant}_{experiment}.nc`
- `n34 (member_id, time)`, `trop (member_id, time)`, `n34r (member_id, time)` — all K, raw (no anomaly/climatology removed, no rescaling); source variable `TS`

`lens2_ar6_data/ar6_CESM2-LE_{variant}_{experiment}.nc`
- `tas (member_id, time, region)` — 2 m temperature, K; `abbrevs` and `names` non-dim coords; source variable `TREFHT`

Scalar vars on each file: `forcing_variant`, `experiment`, `source_id="CESM2-LE"`.

---

## CMIP7 pipeline

Source: CMIP7 files on ESGF, found through the ESGF STAC catalogs (`discovery.east.esgf.io`, `discovery.west.esgf.io`), anonymous access. Computes Niño 3.4, relative Niño 3.4, and AR6 regional averages of `tas` and `pr` (with global means).

CMIP7 has no public Zarr copy like the Pangeo CMIP6 one (checked December 2026). The script builds a local **virtual Zarr store** (Icechunk) that holds only references to the ESGF files, then streams the data to compute the index. No global fields are saved, but nearly the full files are transferred.

Variables: `ts_tavg-u-hxy-u` for Niño 3.4; `tas_tavg-h2m-hxy-u` and `pr_tavg-u-hxy-u` for AR6 regions. These are the CMIP7 equivalents of `ts`, `tas` and `pr` (Amon).

Experiments (concentration-driven runs only): `historical`, `piControl`, `1pctCO2`, `abrupt-4xCO2`, `scen7-h`, `scen7-m`, `scen7-vl`. CMIP7 is still being published, so each model is processed with whatever it has.

### Usage

These scripts need their own environment, with pinned package versions:

```bash
conda env create -f environment-cmip7.yml
conda activate cmip7-arco

python check_cmip7.py                                # what is new in the catalogs, for all outputs and experiments
python cmip7_n34.py --dry-run                        # list new or changed data and sizes; writes nothing
python cmip7_n34.py > run_cmip7_n34.log 2>&1         # all models
python cmip7_n34.py --source CanESM6-0-MR            # one or more models
python cmip7_n34.py --max-members 3                  # first 3 members per experiment
python cmip7_n34.py --source GFDL-ESM4p5 --connections 1   # GFDL limits request rates

python cmip7_n34r.py > run_cmip7_n34r.log 2>&1       # relative Niño 3.4; same options
python cmip7_ar6.py > run_cmip7_ar6.log 2>&1         # AR6 regions, tas (default); same options
python cmip7_ar6.py --variable pr > run_cmip7_ar6_pr.log 2>&1

python qc_cmip7_n34.py                               # QC check on n34 files, including scenario joins
```

`check_cmip7.py` downloads no model data. It updates `cmip7_catalog_snapshot.csv`, the list of current datasets at the last check; commit that file to keep a history of what was published when.

Rerun the same command to retry failures or pick up newly published members; finished members are skipped. Run only one instance at a time, because the local store does not support concurrent writers.

### Output

`cmip7_n34_data/n34_{institution_id}_{source_id}_{experiment_id}.nc`
- `n34 (member_id, time)` — Niño 3.4 index, K; with the dataset version, grid and catalog parent label of each member

`cmip7_n34r_data/n34r_{institution_id}_{source_id}_{experiment_id}.nc`
- `n34`, `trop`, `n34r` `(member_id, time)` — K, raw, defined as in the CMIP6 pipeline; same member information

`cmip7_ar6_data/ar6_{institution_id}_{source_id}_{experiment_id}.nc`
- `tas (member_id, time, region)` and `tas_global (member_id, time)` — K; `abbrevs` and `names` non-dim coords

`cmip7_ar6_pr_data/ar6_pr_{institution_id}_{source_id}_{experiment_id}.nc`
- `pr` and `pr_global`, same layout — kg m⁻² s⁻¹ (×86400 for mm/day)

`members/` in each output directory holds one file per member (restart checkpoints), and `cmip7_refs.icechunk/` is the reference store. Both can be regenerated.

When joining `historical` and scenario runs, match the realization number (`r1`, `r2`, ...). Select the historical run up to December 2021 first, because a few runs end later. The catalog's parent labels are unreliable for some models; see `specs/cmip7_n34.md`.

---

## Common conventions

The CMIP6 and CESM2-LE pipelines share these design conventions (see `specs/` for full details; for CMIP7 differences see `specs/cmip7_n34.md`):

- **Variable split:** surface temperature (`ts`/`TS`) for Niño 3.4; 2 m air temperature (`tas`/`TREFHT`) for AR6 regions — to match the ATLAS precomputed reference dataset.
- **Relative Niño 3.4 index (`n34r`):** Niño 3.4 minus the tropical-mean (20°S–20°N, all longitudes, ocean-only via `regionmask` land mask) surface temperature — removes the tropics-wide warming trend to isolate ENSO variability (van Oldenborgh et al. 2021; L'Heureux, Tippett et al. 2024). Output is **raw and unscaled**: no climatology/anomaly removal, no variance-matching rescaling — deliberately, so downstream work can explore alternative base periods and scalings from the same raw quantities. See `specs/cmip6_n34r.md` for the full derivation, including measured evidence for using `ts` + an ocean mask instead of `tos`.
- **AR6 regions:** `regionmask.defined_regions.ar6.all` — 58 WGI reference regions (46 land + 12 ocean), latitude-weighted.
- **NaN handling:** any NaN in a member's output drops that member entirely (no partial output); dropped members are listed in the run log and `NOTES.md`.
- **Grid matching:** arithmetic on fields, masks or weights with different coordinates raises an error (`cmip6_utils.py`).
- **Restarts:** existing output files are skipped; re-run with `--institution`/`--source` (CMIP6) or `--variant`/`--experiment` (LENS2) after deleting the target file.
- **Atomic writes:** output is written to `<filename>.tmp` first, then renamed — no corrupt partial files on failure.
- **QC thresholds:** range 250–315 K, standard deviation ≥ 0.1 K.
