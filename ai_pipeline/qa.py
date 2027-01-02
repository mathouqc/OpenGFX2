#!/usr/bin/env python3
"""Exams for the QA agent (.claude/agents/sprite-qa-reviewer.md), and the copies of rejected sprites that they are made of.

    python ai_pipeline/qa.py exam DIR --seed 1            draw the known cases of ai_pipeline/qa_cases, unnamed and shuffled
    python ai_pipeline/qa.py score DIR [DIR ...] --seed 1 what the agent and check_sprites.py found and missed
    python ai_pipeline/qa.py cases                        list the known cases

--part 2/4 takes the second quarter of the exam, to share it between agents. --cases takes some of the cases only.
Use the same --seed and --cases for the score. DIR/exam.txt tells the agent what to do.

A case is a block with a known defect, or a good one, with its pixels: <case>.npz and <case>.json. The review server adds one
whenever the user rejects a block, and nothing ever deletes it: the pixels, the tags and the note stay for later work on the
tools. "counted": false in the .json keeps a case whose truth is not certain out of the totals.
"""
import argparse
import json
import random
import re
import sys
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "graphics")]
from ai_pipeline import check_sprites  # noqa: E402
from ai_pipeline.check_sprites import Sprite, enlarged_outline  # noqa: E402
from ai_pipeline.review_server import build_palette_and_recolours  # noqa: E402

CASES = ROOT / "ai_pipeline/qa_cases"
KINDS = ("wheels", "company", "edges", "holes", "direction", "size", "consistency", "fidelity")
KIND_OF_TAG = {"recolour": "company", "alignment": "size", "halo": "edges", "style": "fidelity"}
INSTRUCTIONS = """Look for defects in the 4x sprites of the pictures of this folder. Each picture is one block: 1x above 4x, in blue, then in red.
Work only from this folder: do not look into the repository, its history or its known cases.

Write answers.json here, with every block, and an empty list for a block without defect:
{{"case_01": [{{"view": 2, "kind": "wheels", "what": "the rear wheel is cut off"}}], "case_02": []}}
"view" is the number above the sprite, or null for the whole block. "kind" is one of: {kinds}.
Report only what you would send back.

Blocks:
{blocks}
"""


class StoredSprite(Sprite):
    """A sprite of a case: the same as in the catalog when it was saved."""

    def __init__(self, arrays: dict, number: int, palette: np.ndarray):
        self.old = arrays[f"old_{number}"]
        self.old_colours, self.old_solid = palette[self.old], self.old != 0
        self.solid = arrays[f"solid_{number}"]
        self.indices = arrays.get(f"indices_{number}")
        if self.indices is None:
            self.colours = arrays[f"colours_{number}"].astype(float)
        else:
            self.brightness = arrays[f"brightness_{number}"].astype(float)
            self.colours = self.recoloured(palette)
        outline = enlarged_outline(self)
        self.overlap = float((outline & self.solid).sum() / max(1, (outline | self.solid).sum()))
        self.colour_gap = None


def arrays_of(sprites: list) -> dict:
    arrays = {}
    for number, sprite in enumerate(sprites):
        arrays[f"old_{number}"], arrays[f"solid_{number}"] = sprite.old, sprite.solid
        if sprite.indices is None:
            arrays[f"colours_{number}"] = sprite.colours.astype(np.uint8)
        else:
            arrays[f"indices_{number}"] = np.where(sprite.solid, sprite.indices, 0).astype(np.uint8)
            arrays[f"brightness_{number}"] = np.where(sprite.solid, sprite.brightness, 128).astype(np.uint8)
    return arrays


def write_facts(path: Path, facts: dict) -> None:
    path.write_text(json.dumps(facts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def save_case(name: str, sprites: list, facts: dict, folder: Path = CASES) -> None:
    """facts: subject, category, origin, defects [{"views": [2, 4] or [], "kinds": [...] or [], "note": "..."}]; none if it is good."""
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / f"{name}.npz", **arrays_of(sprites))
    write_facts(folder / f"{name}.json", {**facts, "sprites": len(sprites)})


def load_cases(folder: Path = CASES) -> dict:
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))}


def case_sprites(name: str, facts: dict, palette: np.ndarray, folder: Path = CASES) -> list:
    with np.load(folder / f"{name}.npz") as stored:
        arrays = dict(stored)
    return [StoredSprite(arrays, number, palette) for number in range(facts["sprites"])]


def remember_review(catalog, uid: str, review: dict, folder: Path = CASES) -> None:
    """Called for every review: a rejected block becomes a case. If the same pixels are approved after all, it stays but no longer counts."""
    item = catalog.items[uid]
    name = f"rejected_{re.sub(r'[^A-Za-z0-9_]', '_', item['block_id'])}_{review['image'][:8]}"
    if review["status"] != "rejected":
        path = folder / f"{name}.json"
        if path.is_file():
            facts = {**json.loads(path.read_text(encoding="utf-8")), "counted": False, "withdrawn": review["status"]}
            write_facts(path, facts)
        return
    if not catalog.is_image_of(uid, review["image"]):  # the files changed since: these are not the pixels that were rejected
        return
    chosen = review.get("sprite_idx")
    save_case(name, [Sprite(catalog, uid, number) for number in range(item["sprite_count"])], {
        "subject": item.get("description", ""), "category": item["category"], "origin": "rejected by the user",
        "block": uid, "image": review["image"], "tags": review["tags"], "date": date.today().isoformat(),
        "defects": [{"views": [] if chosen is None else [chosen + 1],
                     "kinds": sorted({KIND_OF_TAG[tag] for tag in review["tags"] if tag in KIND_OF_TAG}), "note": review["note"]}]}, folder)


def exam_names(cases: dict, seed: int, part: str) -> dict:
    """{name in the exam: case}, always the same for the same cases, seed and part."""
    order = sorted(cases)
    random.Random(seed).shuffle(order)
    which, parts = (int(number) for number in part.split("/"))
    return {f"case_{number:02}": name for number, name in enumerate(order, 1) if number % parts == which % parts}


def wrong_answers(names: list, answers: dict) -> list:
    """What is missing in the answers, or cannot be read."""
    wrong = []
    for name in names:
        if not isinstance(answers.get(name), list):
            wrong.append(f"{name}: no list of defects")
            continue
        for defect in answers[name]:
            if not isinstance(defect, dict) or defect.get("kind") not in KINDS or not defect.get("what") or type(defect.get("view")) not in (int, type(None)):
                wrong.append(f"{name}: cannot read {defect}")
    return wrong


def is_found(defect: dict, found: list) -> bool:
    """One of the reports names this defect: a view it is in (or the block as a whole), and its kind if that is known."""
    return any((view is None or not defect["views"] or view in defect["views"]) and (not defect["kinds"] or kind in defect["kinds"]) for view, kind, _ in found)


def found_by_script(sprites: list, category: str) -> list:
    return [(number, kind, what) for number, sprite in enumerate(sprites, 1) for kind, what in check_sprites.check_sprite(sprite, category)]


def chosen_cases(names: str) -> dict:
    cases = load_cases()
    unknown = set(filter(None, names.split(","))) - set(cases)
    if unknown:
        sys.exit(f"No such case: {', '.join(sorted(unknown))}")
    return {name: facts for name, facts in cases.items() if not names or name in names.split(",")}


def score(folders: list, seed: int, cases: dict, palette: np.ndarray) -> dict:
    counts = dict.fromkeys(("bad", "agent", "script", "either", "good", "agent_alarm", "script_alarm"), 0)
    for folder in folders:
        part = json.loads((folder / "exam.json").read_text(encoding="utf-8"))["part"]
        names, path = exam_names(cases, seed, part), folder / "answers.json"
        answers = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        wrong = wrong_answers(list(names), answers)
        if wrong:
            print(f"{folder} not counted: {'; '.join(wrong)}")
            continue
        for exam_name, name in names.items():
            facts, by_agent = cases[name], [(defect.get("view"), defect["kind"], defect["what"]) for defect in answers[exam_name]]
            by_script = found_by_script(case_sprites(name, facts, palette), facts["category"])
            words = "; ".join(f"{view or 'all'} {kind}: {what}" for view, kind, what in by_agent)
            if not facts.get("counted", True):
                print(f"(not counted) {exam_name} {name}: {words or 'nothing'}")
                continue
            if not facts["defects"]:
                counts["good"] += 1
                counts["agent_alarm"] += bool(by_agent)
                counts["script_alarm"] += bool(by_script)
                print(f"{'ALARM ' if by_agent else 'ok    '} {exam_name} {name} is good. {words}")
                continue
            agent, script = (any(is_found(defect, found) for defect in facts["defects"]) for found in (by_agent, by_script))
            counts["bad"] += 1
            counts["agent"] += agent
            counts["script"] += script
            counts["either"] += agent or script
            print(f"{'found ' if agent else 'MISSED'} {exam_name} {name} (script: {'found' if script else 'missed'}): "
                  f"{'; '.join(defect['note'] for defect in facts['defects'])}\n         agent: {words or 'nothing'}")
    print(f"\nDefects found: agent {counts['agent']}, script {counts['script']}, either {counts['either']} of {counts['bad']}"
          f"\nFalse alarms on good blocks: agent {counts['agent_alarm']}, script {counts['script_alarm']} of {counts['good']}")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("exam", "score", "cases"))
    parser.add_argument("folders", nargs="*", metavar="DIR")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--part", default="1/1", help="which part of the exam, such as 2/4")
    parser.add_argument("--cases", default="", help="names of cases, with commas between them")
    options = parser.parse_args()
    if options.command == "cases":
        for name, facts in load_cases().items():
            print(f"{name}  {facts['subject']}  [{facts['origin']}]  {'; '.join(defect['note'] for defect in facts['defects']) or 'good'}")
        return
    if not options.folders:
        parser.error("name a folder")
    meta = build_palette_and_recolours()
    palette, red_ramp = np.array([colour[:3] for colour in meta["dos_palette"]], np.float64), meta["cc_ramps"]["Red"]
    if options.command == "score":
        score([Path(name) for name in options.folders], options.seed, chosen_cases(options.cases), palette)
        return
    folder, lines, cases = Path(options.folders[0]), [], chosen_cases(options.cases)
    folder.mkdir(parents=True, exist_ok=True)
    for exam_name, name in exam_names(cases, options.seed, options.part).items():
        subject = cases[name]["subject"]
        check_sprites.draw_block(exam_name, subject, case_sprites(name, cases[name], palette), palette, red_ramp, folder)
        lines.append(f"{exam_name}: {subject}")
    (folder / "exam.json").write_text(json.dumps({"part": options.part}), encoding="utf-8")
    (folder / "exam.txt").write_text(INSTRUCTIONS.format(kinds=", ".join(KINDS), blocks="\n".join(lines)), encoding="utf-8")
    print(f"{len(lines)} blocks in {folder}: have a fresh agent follow exam.txt")


if __name__ == "__main__":
    main()
