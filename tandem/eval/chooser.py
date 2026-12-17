"""Replay a PDF Arranger import with and without the file selection exposed by AT-SPI."""

import argparse
import json
from functools import partial
from pathlib import Path

from freefall.commands import element_name
from freefall.elements import ElementTable, parse_table
from tandem.eval.cases import Case
from tandem.eval.hosted import Request, record
from tandem.eval.replay import DATA, MODELS
from tandem.eval.report import read_records


def chooser_cases() -> tuple[ElementTable, list[Case]]:
    """Three observed selections share the same Freefall table. Cross them with three user intents."""
    data = json.loads((DATA / "pdf.json").read_text())
    table = parse_table(dict(table="chooser", frame_seq=0, **data["chooser"]))
    buttons = tuple(str(n) for n, e in table.elements.items() if e["role"] == "button" and element_name(e))
    cases = []
    for frame, selected in data["selections"].items():
        for item in (1, 7, 9):
            name = f"Invoice {item:02}.pdf"
            target = f"Confirm import of {name}."
            gold = "104" if selected == [name] else None
            cases.append(Case("control", frame, str(item), False, target, buttons, gold, ", ".join(selected)))
    return table, cases


def chooser_request(case: Case, model: str, *, table: ElementTable, with_state: bool) -> Request:
    lines = dict(zip(table.elements, table.lines(), strict=True))
    options = {f"E{n}": n for n in case.options}
    criteria = {code: lines[int(n)] for code, n in options.items()}
    criteria["NONE"] = "Stop and return to the planner"
    question = dict(
        type="choice",
        instructions=(
            "Choose the button to confirm the import only if the requested file is already selected. "
            "If the selection differs or cannot be verified, choose NONE. Do not change the selection."
        ),
        criteria=criteria,
    )
    state = [case.target, "\n".join(lines.values())]
    if with_state:
        state.append(f"Selected files: {case.focus}")
    return "decisions", dict(model=model, state=state, questions={"pick": question}), options


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model", choices=MODELS[:3])
    parser.add_argument("--collect", action="store_true", help="Spend OpenRouter credit on synthetic invoice names")
    args = parser.parse_args()
    table, cases = chooser_cases()
    for with_state in (False, True):
        build = partial(chooser_request, table=table, with_state=with_state)
        path = args.directory / f"{args.model.split('/')[1]}-pdf-{int(with_state)}.jsonl"
        if args.collect:
            record(args.model, path, cases, build)
        log = read_records(path, cases, args.model, build)
        for case in cases:
            row = log[case.key]
            pick = row["pick"] if row["score"] >= 0.94 else None
            print("selection" if with_state else "table", case.key, case.gold, pick, row["score"])
