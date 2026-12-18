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
| Android | Android Studio JBR (OpenJDK 25.0.4.1), Gradle 9.7.1, SDK platforms 34/35/36/37.0, build-tools 34.0.0/36.0.0, NDK, emulator, adb | M02 pins AGP 9.5.3, Kotlin 2.4.21, KSP 2.3.16, CameraX 1.7.0, Room 2.8.5, Compose BOM 2026.09.00 (newer BOM needs compileSdk 37.1, not installed). Test AVD `margatlas_api34` (API 34 x86_64, emulated rear camera, 1.5 GB) created; the user's `guardtest` AVD untouched |
| Memory | Gradle daemon (2 GB heap) + emulator + desktop exceeded RAM once (process killed, exit 137) | `check_mobile.sh` stops the Gradle daemon before instrumented tests; emulator run with `-memory 1536 -cores 2` |
| PyTorch (M06) | torch 2.16.0+cpu, torchvision 0.29.1+cpu from the PyTorch CPU index (optional `vision` extra) | CPU build by default; GPU allowed from 2026-12-19 via the `vision-cuda` extra (torch 2.16.0+cu132, ~0.8 GB VRAM at batch 4, 720 px) |
| Node | node 20.18.0, npm, pnpm | frontend module |
| Database | PostgreSQL server installed and active; **PostGIS not installed**; Docker CLI 29.10.2, daemon inactive | backend module: install `postgis` via pacman (local, no containers required) |
| GDAL | not installed | not needed until exports module; prefer pure-Python writers where adequate |

Re-run `scripts/setup_endeavouros.sh` to print the current tool report.

## Licensing notes

No model weights or datasets are used in M01. Each later module must record, for every weight file or
dataset, the license as read from the **official** source (URL + date) in `ModelRef.license`/`license_url`
and in `docs/STATUS.md` before use. Repository license: not yet chosen by the team (blocker for any
public release).
