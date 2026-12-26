#!/usr/bin/env python3
"""
Cross-platform (Windows / Linux / WSL) build wrapper for OpenGFX2.

Runs the exact upstream graphics generation, NML preprocessing, nmlc compilation,
OBG generation, and TAR/ZIP packaging steps without modifying upstream scripts.

Key Windows fixes handled transparently:
- Runs graphics/generate_graphics.py inside `if __name__ == "__main__"` so
  multiprocessing `spawn` in graphics/custom_dither.py works cleanly.
- Forces UTF-8 I/O (PYTHONUTF8=1) for upstream scripts reading .lng / .pnml files.
- Packages .tar and .zip using Python's stdlib `tarfile` and `zipfile`.
"""

import argparse
import datetime
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER_VERSION = "0.9"
BASESET_GRFS = [
    "ogfx2c_arctic",
    "ogfx2e_extra",
    "ogfx2h_tropical",
    "ogfx2i_logos",
    "ogfx2t_toyland",
    "ogfx21_base",
]
BASESET_DOCS = [
    ("README.md", "readme.md"),
    ("LICENSE", "license.txt"),
    ("CHANGELOG.md", "changelog.md"),
]


def get_venv_tool(name: str) -> str:
    """Resolve an executable inside the current Python environment (or PATH)."""
    scripts_dir = Path(sys.executable).parent
    for candidate in (scripts_dir / f"{name}.exe", scripts_dir / name):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Could not locate executable '{name}' in {scripts_dir} or PATH.")


def get_repo_version_info() -> dict:
    """Replicate findversion.sh metadata using pure git read commands."""
    def git_out(args: list[str]) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""

    full_hash = git_out(["rev-parse", "--verify", "HEAD"])
    short_hash = full_hash[:10]
    ci_date = git_out(["show", "-s", "--pretty=format:%ci", "HEAD"])
    iso_date = ci_date.split(" ")[0].replace("-", "") if ci_date else datetime.date.today().strftime("%Y%m%d")
    branch = git_out(["symbolic-ref", "-q", "HEAD"]).split("/")[-1]
    tag = git_out(["name-rev", "--name-only", "--tags", "--no-undefined", "HEAD"]).removesuffix("^0")

    if tag:
        version = tag
    else:
        version = f"{iso_date}-{branch}-g{short_hash}" if short_hash else f"{iso_date}-local"

    d = datetime.date(int(iso_date[:4]), int(iso_date[4:6]), int(iso_date[6:8]))
    baseset_version = str((d - datetime.date(2000, 1, 1)).days)

    return {
        "REPO_HASH": full_hash,
        "REPO_DATE": iso_date,
        "REPO_VERSION": version,
        "NAMING_VERSION": version,
        "BASESET_VERSION": baseset_version,
        "USER_VERSION": USER_VERSION,
    }


def run_graphics(max_scale: int, fast: bool = True) -> None:
    """Execute upstream graphics/generate_graphics.py safely under Windows spawn."""
    fonts_dir = ROOT / "graphics" / "fonts" / "openttd-ttf"
    if not fonts_dir.is_dir():
        raise FileNotFoundError(
            f"Missing {fonts_dir}. Clone https://github.com/OpenTTD/OpenTTD-TTF into graphics/fonts/openttd-ttf first."
        )

    graphics_dir = str(ROOT / "graphics")
    root_dir = str(ROOT)
    for p in (root_dir, graphics_dir):
        if p not in sys.path:
            sys.path.insert(0, p)

    # Ensure spawned multiprocessing workers can import ai_pipeline, custom_dither & tools
    existing_pp = os.environ.get("PYTHONPATH", "")
    pp_parts = [p for p in existing_pp.split(os.pathsep) if p]
    for p in (root_dir, graphics_dir):
        if p not in pp_parts:
            pp_parts.insert(0, p)
    os.environ["PYTHONPATH"] = os.pathsep.join(pp_parts)

    fast_mod = None
    if fast:
        import ai_pipeline.fast_dither as fast_mod
        fast_mod.install_patches()

    os.chdir(ROOT)
    old_argv = sys.argv[:]
    try:
        # Keep argv[0] pointing to this guarded launcher so Windows multiprocessing
        # `spawn` imports ai_pipeline/build.py instead of re-executing generate_graphics.py.
        sys.argv = [str(Path(__file__).resolve()), str(max_scale)]
        runpy.run_path(str(ROOT / "graphics" / "generate_graphics.py"), run_name="opengfx2_generate_graphics")
    finally:
        sys.argv = old_argv
        if fast_mod is not None:
            fast_mod.shutdown_pool()


def run_subprocess(cmd: list[str], cwd: Path) -> None:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    print(f"[build] ({cwd.relative_to(ROOT) if cwd != ROOT else '.'}) $ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=cwd, env=env, check=True)


def build_variant(variant: str, info: dict, skip_graphics: bool = False) -> tuple[Path, Path]:
    """Build either 'highdef' (32ez, zoom 4) or 'classic' (8, zoom 1)."""
    if variant == "highdef":
        zoom_code = "32ez"
        max_scale = 4
        label = "HighDef"
    elif variant == "classic":
        zoom_code = "8"
        max_scale = 1
        label = "Classic"
    else:
        raise ValueError(f"Unknown variant: {variant}")

    if not skip_graphics:
        print(f"=== Step 1/4: Generating graphics (scale={max_scale}) ===", flush=True)
        run_graphics(max_scale)

    python_exe = sys.executable
    nmlc_exe = get_venv_tool("nmlc")
    baseset_dir = ROOT / "baseset"
    baseset_ver = info["BASESET_VERSION"]

    print(f"=== Step 2/4: Preprocessing PNML and compiling GRFs ({zoom_code}) ===", flush=True)
    for grf in BASESET_GRFS:
        pnml_rel = f"baseset/{grf}.pnml"
        run_subprocess(
            [python_exe, "templates/nml_preprocessor.py", pnml_rel, baseset_ver, zoom_code],
            cwd=ROOT,
        )
        nml_file = f"{grf}_{zoom_code}.nml"
        md5_file = f"{grf}_{zoom_code}.md5"
        run_subprocess(
            [nmlc_exe, "-p", "DOS", "--quiet", "-c", nml_file, "--md5", md5_file],
            cwd=baseset_dir,
        )

    print(f"=== Step 3/4: Generating OBG metadata ({zoom_code}) ===", flush=True)
    run_subprocess(
        [python_exe, "baseset/baseset_generate_obg.py", baseset_ver, USER_VERSION, zoom_code, "baseset/"],
        cwd=ROOT,
    )

    print(f"=== Step 4/4: Packaging TAR and ZIP ({label}) ===", flush=True)
    pkg_name = f"OpenGFX2_{label}-{info['NAMING_VERSION']}"
    tar_path = baseset_dir / f"{pkg_name}.tar"
    zip_path = baseset_dir / f"{pkg_name}.zip"
    obg_name = f"opengfx2_{zoom_code}.obg"

    with tarfile.open(tar_path, "w") as tf:
        for src_name, dst_name in BASESET_DOCS:
            tf.add(ROOT / src_name, arcname=f"{pkg_name}/{dst_name}")
        tf.add(baseset_dir / obg_name, arcname=f"{pkg_name}/{obg_name}")
        for grf in BASESET_GRFS:
            grf_name = f"{grf}_{zoom_code}.grf"
            tf.add(baseset_dir / grf_name, arcname=f"{pkg_name}/{grf_name}")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(tar_path, arcname=tar_path.name)

    print(f"[build] Done: {tar_path.relative_to(ROOT)} ({tar_path.stat().st_size / (1024*1024):.2f} MiB)")
    print(f"[build] Done: {zip_path.relative_to(ROOT)} ({zip_path.stat().st_size / (1024*1024):.2f} MiB)")
    return tar_path, zip_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build OpenGFX2 basesets cleanly on Windows/Linux.")
    parser.add_argument(
        "--target",
        choices=["highdef", "classic", "all", "graphics"],
        default="highdef",
        help="Build target (default: highdef)",
    )
    parser.add_argument(
        "--skip-graphics",
        action="store_true",
        help="Skip graphics/generate_graphics.py (useful if graphics are already up to date)",
    )
    args = parser.parse_args()

    os.environ["PYTHONUTF8"] = "1"
    info = get_repo_version_info()
    print(
        f"[build] Version={info['NAMING_VERSION']} BasesetVersion={info['BASESET_VERSION']} UserVersion={USER_VERSION}",
        flush=True,
    )

    if args.target == "graphics":
        run_graphics(4)
    elif args.target == "highdef":
        build_variant("highdef", info, skip_graphics=args.skip_graphics)
    elif args.target == "classic":
        build_variant("classic", info, skip_graphics=args.skip_graphics)
    elif args.target == "all":
        build_variant("highdef", info, skip_graphics=args.skip_graphics)
        build_variant("classic", info, skip_graphics=True)


if __name__ == "__main__":
    main()
