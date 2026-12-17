# Development environment (audited 2026-12-18 on the team laptop)

| Item | Found | Decision |
|---|---|---|
| OS | EndeavourOS, kernel 7.3.8-arch1-1, KDE (Wayland) | setup script uses pacman |
| CPU / RAM | 12 threads; **15 GiB RAM** reported by `free` (brief said 12 GB); swap 8.8 GiB, ~8.5 GiB in use at audit time | bounded-memory processing: streaming CSV, chunked hashing, sequential stages |
| GPU | NVIDIA GeForce RTX 3050 Laptop, **6144 MiB VRAM**, driver 620.85.02, CUDA UMD 13.5 | GPU optional; `MARGATLAS_DEVICE=cpu` default; cap via `MARGATLAS_MAX_GPU_MEM_MB` |
| GPU contention | A ComfyUI process held ~1.85 GiB VRAM and ~1.3 GiB RAM during the audit | stop it before GPU inference; budget ≤ ~3.5 GB VRAM |
| Python | system 3.14.10; uv 0.13.15 provides CPython 3.12.16 | project pinned to `>=3.12,<3.14`, runs on uv-managed 3.12 (wheel availability for later ML/geo deps) |
| Python deps (M01) | pydantic 2.14.4; dev: pytest 9.2.0, jsonschema 4.26.0, ruff 0.17.8; hatchling 1.33.0 | exact pins + `processing/uv.lock` |
| Media | ffmpeg/ffprobe n9.1 | used by validator (video probe) and synthetic video test |
| Android | Android Studio JBR (OpenJDK 25.0.4.1), Gradle 9.7.1, SDK platforms 34/35/36/37.0, build-tools 34.0.0/36.0.0, NDK, emulator, adb | M02; AGP/Kotlin versions to be chosen against this toolchain in M02 |
| Node | node 20.18.0, npm, pnpm | frontend module |
| Database | PostgreSQL server installed and active; **PostGIS not installed**; Docker CLI 29.10.2, daemon inactive | backend module: install `postgis` via pacman (local, no containers required) |
| GDAL | not installed | not needed until exports module; prefer pure-Python writers where adequate |

Re-run `scripts/setup_endeavouros.sh` to print the current tool report.

## Licensing notes

No model weights or datasets are used in M01. Each later module must record, for every weight file or
dataset, the license as read from the **official** source (URL + date) in `ModelRef.license`/`license_url`
and in `docs/STATUS.md` before use. Repository license: not yet chosen by the team (blocker for any
public release).
