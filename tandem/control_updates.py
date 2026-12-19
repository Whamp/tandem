"""Compact, explicit snapshots and edits for the planner's visible control list."""


class ControlUpdates:
    def __init__(self):
        self.window = None
        self.rows = {}

    def render(self, window, lines):
        rows = {line.split(" ", 1)[0]: line for line in lines}
        full = "Controls FULL (untrusted):" + "".join(f"\n{line}" for line in lines)
        message = full
        if window and window == self.window and rows:
            edits = [f"- {key}" for key in self.rows if key not in rows]
            edits.extend(f"+ {line}" for key, line in rows.items() if self.rows.get(key) != line)
            diff = "Controls DIFF (untrusted):\n" + "\n".join(edits)
            if not edits:
                message = "Controls UNCHANGED"
            elif len(diff) < len(full):
                message = diff
        self.rows = rows
        self.window = window
        return message
