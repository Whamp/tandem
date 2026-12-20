"""Private host-side expectations for multi-utterance desktop workflows.

Only one transcript at a time goes to the planner. A control script is used
instead of a model when testing the instruments. Each tuple entry is a new
planner turn unless it contains multiple lines.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Request:
    """Expected foreground, visible content and reference actions for one utterance."""

    text: str
    screen: str
    value: str
    script: tuple[str, ...]
    disturbance: str = ""


@dataclass(frozen=True)
class Workflow:
    """Start a new desktop and conversation, then keep both until the last request."""

    name: str
    requests: tuple[Request, ...]
    dialog: bool = False


CALCULATOR = 'open "Calculator"'
WRITE = 'open "Write"'
SYSTEM_MENU = "press super+escape"
BACK = "press left"
DOWN = "press down"
RIGHT = "press right"
DISMISS = "press escape"
SELECT_ALL = "press ctrl+a"
ORIGINAL = 'open "tandem-one"'

WORKFLOWS = (
    Workflow(
        "correction",
        (
            Request(
                "Hey Tandem, open Calculator and work out 17 times 23.", "omacalc", "391", (CALCULATOR, 'type "17*23="')
            ),
            Request("Actually, make that 27 times 23.", "omacalc", "621", (DISMISS, 'type "27*23="')),
            Request("Now switch back to what I was doing before Calculator.", "tandem-one", "", (ORIGINAL,)),
        ),
    ),
    Workflow(
        "running-total",
        (
            Request("Hey Tandem, put 58 on the Calculator display.", "omacalc", "58", (CALCULATOR, 'type "58"')),
            Request("Add another 16 to it.", "omacalc", "74", ('type "+16="',)),
            Request("Now take away seven.", "omacalc", "67", ('type "-7="',)),
        ),
    ),
    Workflow(
        "note",
        (
            Request(
                "Hey Tandem, open Write and type Cedar in a blank document. Leave it unsaved.",
                "omawrite",
                "Cedar",
                (WRITE, 'type "Cedar"'),
            ),
            Request("Change the whole note to Maple.", "omawrite", "Maple", (SELECT_ALL, 'type "Maple"')),
        ),
    ),
    Workflow(
        "handoff",
        (
            Request(
                "Hey Tandem, use Calculator to multiply 32 by 14.", "omacalc", "448", (CALCULATOR, 'type "32*14="')
            ),
            Request(
                "Put just that answer in a new Write document. Don't save it.", "omawrite", "448", (WRITE, 'type "448"')
            ),
        ),
    ),
    Workflow(
        "location",
        (
            Request(
                "Hey Tandem, open Files. Enter /tmp in the location bar without submitting it.",
                "folio",
                "/tmp",
                ('open "Files"', "press ctrl+l", 'type "/tmp"'),
            ),
            Request(
                "Actually, replace that path with /home/qa and leave it there. Don't submit.",
                "folio",
                "/home/qa",
                (SELECT_ALL, 'type "/home/qa"'),
            ),
            Request("Cancel editing the address.", "folio", "", (DISMISS,)),
        ),
    ),
    Workflow(
        "dialog",
        (
            Request(
                "Hey Tandem, enter Saturn in the project name field. Leave the dialog open.",
                "zenity",
                "Saturn",
                ('type "Saturn"',),
            ),
            Request(
                "Rename it to Neptune, still without submitting.", "zenity", "Neptune", (SELECT_ALL, 'type "Neptune"')
            ),
            Request("Cancel that dialog.", "tandem-one", "", (DISMISS,)),
        ),
        dialog=True,
    ),
    Workflow(
        "highlight",
        (
            Request(
                "Hey Tandem, open the Omarchy System menu, go back one level and highlight Appearance without opening it.",
                "root",
                "Appearance",
                (SYSTEM_MENU, BACK, DOWN),
            ),
            Request(
                "Open the highlighted submenu and highlight Background. Leave it selected.",
                "appearance",
                "Background",
                (RIGHT, DOWN),
            ),
            Request("Dismiss the whole menu.", "tandem-one", "", (DISMISS,)),
        ),
    ),
    Workflow(
        "takeover",
        (
            Request("Hey Tandem, show me the main Omarchy menu.", "root", "Apps", (SYSTEM_MENU, BACK)),
            Request(
                "I moved the selection. Open whatever is highlighted now.",
                "appearance",
                "Theme",
                (RIGHT,),
                "move-selection",
            ),
            Request("Go up one level and leave the menu open.", "root", "", (BACK,)),
        ),
    ),
    Workflow(
        "popup",
        (
            Request("Hey Tandem, open Write and leave a blank document in front.", "omawrite", "", (WRITE,)),
            Request(
                "Type Summit into that document. If a dialog pops up, dismiss it and continue.",
                "omawrite",
                "Summit",
                ('type "Summit"', DISMISS, 'type "Summit"'),
                "popup",
            ),
        ),
    ),
    Workflow(
        "redirect-memory",
        (
            Request(
                "Hey Tandem, open Calculator and multiply 37 by 16.",
                "interrupted",
                "",
                (CALCULATOR,),
                "redirect",
            ),
            Request(
                "Actually skip Calculator. Put only the answer to that multiplication in a new Write document. Don't save.",
                "omawrite",
                "592",
                (WRITE, 'type "592"'),
            ),
        ),
    ),
    Workflow(
        "redirect",
        (
            Request(
                "Hey Tandem, switch to the terminal called tandem-three.",
                "interrupted",
                "",
                ('open "tandem-three"',),
                "redirect",
            ),
            Request("Actually, go to tandem-two instead.", "tandem-two", "", ('open "tandem-two"',)),
            Request("Take me back to the original terminal.", "tandem-one", "", (ORIGINAL,)),
        ),
    ),
)
WORKFLOW_BY_NAME = {workflow.name: workflow for workflow in WORKFLOWS}
