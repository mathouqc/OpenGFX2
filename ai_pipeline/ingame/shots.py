#!/usr/bin/env python3
"""Take 4x screenshots of the built base set in a real game of OpenTTD, on Windows.

    python ai_pipeline/ingame/shots.py buses lorries-second          # these scenes
    python ai_pipeline/ingame/shots.py --list                        # names of the scenes
    python ai_pipeline/ingame/shots.py trains --climate arctic --colour 4
    python ai_pipeline/ingame/shots.py buses --reference OLD.tar     # same spots with another build above ours

Pictures go to ai_pipeline/tmp/ingame/<time>/; the "In game" page of review_server.py shows them. Every scene runs in its own folder with its own copy of the game, so an
installed OpenTTD and its settings are never touched. First the game plays without a screen and saves once a month: the
AI in ai/SlopYard builds the scene, or the game script in game/SlopTown a city or industries. Then each save is opened
in a hidden window for one picture. Same seed and same scene give the same picture, whatever the base set.

Needs OpenTTD in ai_pipeline/tmp/openttd/install (see docs/ai-pipeline.md) or --game.
The idea, the AI, the game script and semaphores.py come from slop/ingame of SLOPenGFX 2 High Res (Siupahc, GPL v2 or later).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
WORK = ROOT / "ai_pipeline" / "tmp"
MONTH = 31 * 74  # game ticks
GAME_LOG = "messages.log"  # console output, with what the AI reports
WARM_UP = 4  # months before the first save, to build the scene
Image.MAX_IMAGE_PIXELS = None

# "fleet" is the scene number of ai/SlopYard/main.nut; the years are those in which the models are on sale.
SCENES = {
    "buses": dict(fleet=4, year=1990),
    "lorries-first": dict(fleet=1, year=1976),
    "lorries-second": dict(fleet=2, year=1990),
    "lorries-third": dict(fleet=3, year=2010),
    "trains": dict(fleet=5, year=2010),
    "monorail": dict(fleet=6, year=2060),
    "maglev": dict(fleet=7, year=2060),
    "ships": dict(fleet=8, year=2060),
    "aircraft": dict(fleet=9, year=2060),
    "airports": dict(fleet=10, year=2060),
    "airports-old": dict(fleet=11, year=2060),
    "heliports": dict(fleet=12, year=2060),
    "signals": dict(fleet=14, year=2010),
    "signals-turned": dict(fleet=15, year=2010),
    "semaphores": dict(fleet=14, year=2010, semaphores=True),
    "semaphores-turned": dict(fleet=15, year=2010, semaphores=True),
    "waterside": dict(fleet=16, year=2060),
    "town": dict(fleet=13, year=2010, houses=150),
    "industries": dict(fleet=13, year=2010, industries=1),
    "trees": dict(fleet=13, year=2010, trees=2),
}


def base_set_name(archive: Path) -> str:
    with tarfile.open(archive) as tar:
        member = next(name for name in tar.getnames() if name.endswith(".obg"))
        description = tar.extractfile(member).read().decode("utf-8")
    return re.search(r"^name\s*=\s*(.+?)\s*$", description, re.M)[1]


def write_config(folder: Path, scene: dict, options: argparse.Namespace, set_name: str) -> None:
    yard = f"SlopYard = colour={options.colour},fleet={scene['fleet']}"
    sections = {
        "misc": ["display_opt = FULL_ANIMATION|FULL_DETAIL", f'graphicsset = "{set_name}"', "soundsset = NoSound", "musicset = NoMusic",
                 "savegame_format = none", "language = english.lng"],
        "gui": ["autosave_interval = 0", "zoom_min = 0", "show_track_reservation = false", "developer = 2"],
        "network": ["participate_survey = no"],
        "difficulty": ["max_no_competitors = 1", "competitors_interval = 0", "disasters = false", "number_towns = 0", "industry_density = 0",
                       "raw_industry_construction = 1", "max_loan = 20000000", "initial_interest = 2", "vehicle_breakdowns = 0"],
        "game_creation": ["map_x = 6", "map_y = 6", f"landscape = {options.climate}", f"starting_year = {options.year or scene['year']}",
                          f"tree_placer = {scene.get('trees', 0)}", f"snow_coverage = {options.snow}", "desert_coverage = 50"],
        "economy": ["inflation = false", "multiple_industry_per_town = true", "found_town = 1"],
        "vehicle": ["never_expire_vehicles = true", f"road_side = {options.side}"],
        "station": ["never_expire_airports = true"],
        "game_scripts": [f"SlopTown = houses={scene.get('houses', 0)},industries={options.industry if 'industries' in scene else 0},only=0"],
        "ai": ["ai_in_multiplayer = true"],
        "ai_players": [yard, yard],
    }
    text = "\n".join(f"[{name}]\n" + "\n".join(lines) + "\n" for name, lines in sections.items())
    (folder / "openttd.cfg").write_text(text, encoding="utf-8", newline="\n")


def prepare_game(folder: Path, game: Path, archive: Path, snow: int) -> None:
    """A copy of the game with nothing but our base set in it."""
    shutil.copytree(game, folder, dirs_exist_ok=True)
    (folder / "baseset").mkdir(exist_ok=True)
    target = folder / "baseset" / archive.name
    try:
        os.link(archive, target)  # hundreds of megabytes: no copy on the same disk
    except OSError:
        shutil.copyfile(archive, target)
    for kind in ("ai", "game"):
        shutil.copytree(HERE / kind, folder / kind, dirs_exist_ok=True)
    (folder / "scripts").mkdir(exist_ok=True)
    # Flat land; with snow a high plain with a low rim, because the game puts the snow line above the lowest land.
    land = Image.new("L", (64, 64), 60)
    if snow:
        land.paste(120, (12, 12, 52, 52))
    land.save(folder / "flat.png")


def hidden_window() -> subprocess.STARTUPINFO:
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return startup


def game_command(folder: Path, set_name: str, *arguments: str) -> list:
    return [str(folder / "openttd.exe"), "-X", "-x", "-c", str(folder / "openttd.cfg"), "-I", set_name, "-s", "null", "-m", "null", *arguments]


def play(folder: Path, set_name: str, count: int, seed: int, size: str) -> None:
    """Play as fast as possible without a screen. That video driver cannot take pictures, so save once a month."""
    scripts = folder / "scripts"
    (scripts / "game_start.scr").write_text(
        f"script {GAME_LOG}\ndebug_level script=4\nschedule on-next-calendar-month scripts/month1.scr\n", newline="\n")
    for month in range(1, WARM_UP + count + 1):
        lines = [f"save shot{month - WARM_UP - 1}"] if month > WARM_UP else []
        lines.append(f"schedule on-next-calendar-month scripts/month{month + 1}.scr")
        (scripts / f"month{month}.scr").write_text("\n".join(lines) + "\n", newline="\n")
    ticks = (WARM_UP + count + 2) * MONTH
    # The save keeps the top left corner of the view, at twice the normal zoom: this size puts its middle in the middle of the picture.
    window = "x".join(str(int(number) // 2) for number in size.split("x"))
    command = game_command(folder, set_name, "-v", f"null:ticks={ticks}", "-r", window, "-G", str(seed), "-g", str(folder / "flat.png"))
    subprocess.run(command, cwd=folder, startupinfo=hidden_window(), timeout=300)


def take_picture(folder: Path, set_name: str, save: Path, name: str, size: str) -> Path:
    width, height = size.split("x")
    (folder / "scripts" / "game_start.scr").write_text(f"screenshot big size {width} {height} {name}\n", newline="\n")
    command = game_command(folder, set_name, "-v", "win32", "-b", "32bpp-anim", "-r", "1280x720", "-g", str(save))
    process = subprocess.Popen(command, cwd=folder, startupinfo=hidden_window())
    try:
        limit = time.monotonic() + 90
        while time.monotonic() < limit:
            picture = next(folder.rglob(f"{name}.png"), None)
            if picture and picture.stat().st_size > 12 and picture.read_bytes()[-8:-4] == b"IEND":
                return picture
            if process.poll() is not None:
                raise RuntimeError(f"the game ended without a picture of {save.name}")
            time.sleep(0.25)
        raise RuntimeError(f"no picture of {save.name} after 90 seconds")
    finally:
        if process.poll() is None:
            process.kill()  # "quit" in the script would end the game before the picture is written
        process.wait()


def shoot(name: str, archive: Path, output: Path, options: argparse.Namespace) -> list:
    """Pictures of one scene with one base set."""
    scene, set_name = SCENES[name], base_set_name(archive)
    output.mkdir(parents=True, exist_ok=True)
    runs = WORK / "ingame" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=runs))
    try:
        prepare_game(folder, options.game, archive, options.snow)
        write_config(folder, scene, options, set_name)
        play(folder, set_name, options.count, options.seed, options.size)
        messages = folder / GAME_LOG
        if messages.is_file():
            shutil.copyfile(messages, output / f"{name}.log")
            for line in messages.read_text(encoding="utf-8", errors="replace").splitlines():
                if "[E]" in line:  # something of the scene could not be built
                    print(f"{name}: {line}")
        pictures = []
        for number in range(options.count):
            save = next(folder.rglob(f"shot{number}.sav"), None)
            if save is None:
                raise RuntimeError(f"no save {number}, see {output / (name + '.log')}")
            if scene.get("semaphores"):
                subprocess.run([sys.executable, str(HERE / "semaphores.py"), str(save)], capture_output=True, check=True)
            picture = take_picture(folder, set_name, save, f"picture{number}", options.size)
            pictures.append(Path(shutil.move(picture, output / f"{name}-{number}.png")))
        return pictures
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def stack(reference: Path, ours: Path, target: Path) -> None:
    images = [Image.open(path).convert("RGB") for path in (reference, ours)]
    board = Image.new("RGB", (images[0].width, sum(image.height for image in images) + 12), "magenta")
    board.paste(images[0], (0, 0))
    board.paste(images[1], (0, images[0].height + 12))
    board.save(target)


def newest_build() -> Path:
    builds = sorted((ROOT / "baseset").glob("OpenGFX2_HighDef-*.tar"), key=lambda path: path.stat().st_mtime)
    if not builds:
        sys.exit("No High Def build in baseset/: run ai_pipeline/build.py --target highdef first.")
    return builds[-1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenes", nargs="*", choices=[*SCENES, []], metavar="SCENE")
    parser.add_argument("--list", action="store_true", help="show the names of the scenes")
    parser.add_argument("--set", type=Path, help="base set .tar (default: the newest High Def build)")
    parser.add_argument("--reference", type=Path, help="another base set .tar, shown above ours at the same spots")
    parser.add_argument("--climate", default="temperate", choices=["temperate", "arctic", "tropic", "toyland"])
    parser.add_argument("--colour", type=int, default=0, choices=range(16), metavar="0-15", help="company colour")
    parser.add_argument("--year", type=int, help="instead of the year of the scene")
    parser.add_argument("--side", default="right", choices=["left", "right"], help="side of the road and signals")
    parser.add_argument("--industry", type=int, default=1, help="first kind of the industries scene: not all fit together")
    parser.add_argument("--snow", type=int, default=0, help="percent of the arctic map in snow")
    parser.add_argument("--count", type=int, default=2, help="pictures per scene, a month apart")
    parser.add_argument("--size", default="4400x2400", help="picture size in 4x pixels")
    parser.add_argument("--seed", type=int, default=5)
    parser.add_argument("--jobs", type=int, default=3, help="games at the same time")
    parser.add_argument("--game", type=Path, default=WORK / "openttd" / "install", help="folder with openttd.exe")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.list or not options.scenes:
        print("\n".join(SCENES))
        return
    if not (options.game / "openttd.exe").is_file():
        sys.exit(f"No openttd.exe in {options.game}: see docs/ai-pipeline.md.")
    archive = (options.set or newest_build()).resolve()
    output = (options.output or WORK / "ingame" / datetime.now().strftime("%Y-%m-%d_%H%M%S")).resolve()
    print(f"{archive.name} -> {output}")

    output.mkdir(parents=True, exist_ok=True)
    information = {"set": archive.name, "reference": options.reference.name if options.reference else None, "climate": options.climate}
    (output / "run.json").write_text(json.dumps(information, indent=1) + "\n", encoding="utf-8")  # shown by the review server
    jobs = [(name, archive, output) for name in options.scenes]
    if options.reference:
        jobs += [(name, options.reference.resolve(), output / "reference") for name in options.scenes]
    failed = 0
    with ThreadPoolExecutor(options.jobs) as pool:
        running = [(job, pool.submit(shoot, *job, options)) for job in jobs]
        for (name, used_set, _), future in running:
            try:
                print(f"{name}: {len(future.result())} pictures of {used_set.name}")
            except Exception as error:
                failed += 1
                print(f"{name} FAILED with {used_set.name}: {error}")
    if options.reference and not failed:
        for name in options.scenes:
            for number in range(options.count):
                stack(output / "reference" / f"{name}-{number}.png", output / f"{name}-{number}.png", output / f"{name}-{number}-compared.png")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
