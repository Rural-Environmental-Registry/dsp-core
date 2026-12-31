# Measurement — 1 million properties

Reference load on 15–16 Dec 2026 using Docker Desktop on the host below. Times cover only the interval in which each stage produced data.

## Host

| Item | Value |
|---|---|
| OS | Zorin OS 18.2 (kernel 7.0.0-44) |
| CPU | AMD Ryzen 5 5600X, 6 cores, 12 threads |
| RAM | 32 GB |
| Load disk | NVMe MiWhole CT100 1 TB (M.2, PCIe 3.0 x4) |
| NVMe sequential (manufacturer) | up to 3,572 MB/s read, 3,010 MB/s write |
| Docker Desktop VM | 12 vCPU, 8 GB RAM, 345 GB disk image |

For 1 million properties with **source already loaded** (typical production or JDBC reuse): about **12 h 25 min** and **211 GB** in the DSP pipeline (migration + CSV/GPKG). The **38 GB** source database lives on the origin server and is not included in that time.

If **`fake_brasil_source` must be generated** from scratch (dsp-core menu), add **1 h 15 min** and **38 GB** on the source. Total is about **13 h 40 min** and **249 GB** written across all environments.

| Stage | Time | Size | Notes |
|---|---|---|---|
| Source | 1 h 15 min | 38 GB | Optional: simulated Brazil via dsp-core only |
| Migration | 3 h 39 min | 71 GB geo target + 1.3 GB business DB | — |
| CSV and GPKG | 8 h 43 min | 139 GB | Bucket `dsp-geo-files`; detail below |
| **Total (source exists)** | **12 h 25 min** | **211 GB** | Migration + files |
| **Total (with source generation)** | **13 h 40 min** | **249 GB** | Includes Source row |

### Bucket `dsp-geo-files` — counts and size (16 Dec 2026)

**On-disk footprint (VM):** **139 GB** (`du -sh /data` in `dsp-object-storage`; reading **138.9 GB**). **Logical size (S3):** sum of object `size` from `aws s3 ls --recursive` — **~232 GiB** total; use for download estimates, not disk planning.

| Slice | Objects | On-disk size | Logical size (S3) |
|---|---:|---:|---:|
| **Total** | **44,728** | **139 GB** | **~232 GiB** |
| CSV | 22,364 | ~97 GB | ~161 GiB |
| GPKG | 22,364 | ~42 GB | ~71 GiB |
| State level (`level-2`) | 216 (108 CSV + 108 GPKG) | ~69 GB | ~116 GiB |
| Municipality level (`level-3`) | 44,512 (22,256 + 22,256) | ~70 GB | ~116 GiB |

Per theme (each theme = **5,591** CSV+GPKG pairs: 27 states + 5,564 municipalities). **On-disk:** shares the **139 GB** in proportion to object sizes (SeaweedFS does not report usage per key).

| Theme | Objects (×2 formats) | On-disk size | Logical size (S3) |
|---|---:|---:|---:|
| Properties (`area_of_interest`) | 11,182 | ~69 GB | ~115 GiB |
| Consolidated area | 11,182 | ~34 GB | ~58 GiB |
| Native vegetation | 11,182 | ~35 GB | ~58 GiB |
| River | 11,182 | ~1 GB | ~2 GiB |

## Scenario

| Parameter | Value |
|---|---|
| Properties | 1,000,000 |
| Complex geometry | 10% (~100,000) |
| Complex polygon vertices | 5,000–15,000 |
| Geometry templates | 200 |
| Seed | 112233 |
| Municipality link | yes |
| Extra features | consolidated area, native vegetation, river |
| Files | CSV and GPKG per state and again per municipality |

## Source (`fake_brasil_source`, dsp-core)

**Optional.** Use when seeding the simulated database via the dsp-core menu. If migration already points at a real Postgres (or a previously loaded `fake_brasil`), **skip** this stage; times and sizes below do not apply.

Fresh source generation: about **1 h 15 min** and **38 GB**.

| Step | Time | Size |
|---|---|---|
| Properties | 18 min | 19 GB |
| Consolidated area, native vegetation, rivers | 56 min | 9.2 GB + 9.3 GB + 0.4 GB |
| Meshes (country, states, municipalities) | a few minutes on environment startup | 0.3 GB |
| Indexes | 1 min 24 s | included in sizes above |

## Migration (dsp-job-data-migration)

**3 h 39 min.** Geo target **71 GB**. Business database **1.3 GB**.

| Step | Time | Size on geo target |
|---|---|---|
| Country, states, municipalities | 1.5 min | 0.6 GB |
| Properties and consolidated area | 2 h 29 min | 52 GB and 9.2 GB |
| Native vegetation | 40 min | 9.3 GB |
| Rivers | 7 min | 0.4 GB |
| KPI | 22 min | 578 MB in `dsp.kpi_measure` |

The business database (1.3 GB) is not the geo store. Most of it is two tables: `dsp.area_of_interest` at 665 MB (business copy without full geometry) and `dsp.kpi_measure` at 578 MB.

## CSV and GPKG (dsp-job-geo-file-generation)

**8 h 43 min** of effective publishing and **139 GB** on the SeaweedFS volume.

Time is the sum of intervals while the job wrote to S3 (state and municipality, four themes, CSV and GPKG). **43,864** published and **48** empty in the final job run. At load completion the bucket held **44,728** objects (full set for **5,591** territories). Counts and sizes by format, level, and theme are in the [bucket summary](#bucket-dsp-geo-files--counts-and-size-16-dec-2026) at the top of this document.

### Output

| Code | Download name | Formats |
|---|---|---|
| `area_of_interest` | Properties | CSV and GPKG |
| `area_consolidada` | Consolidated area | CSV and GPKG |
| `vegetacao_nativa` | Native vegetation | CSV and GPKG |
| `rio` | River | CSV and GPKG |

Each territory with data gets **8 files** (4 themes × 2 formats). The catalog has **27** states + **5,573** municipalities (**5,600** territories); in this run **5,591** had a full set in S3 (**9** municipalities without files).

Object key: `{csv|gpkg}/level-{2|3}/{slug}_{theme}.{csv|gpkg}` (see `downloadThemesConfig.json` in `dsp-job-geo-file-generation`).