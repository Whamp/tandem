"""Offline regressions for the Omarchy guest, command transport and smoke checks."""

import asyncio
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall.safety.killswitch import KillSwitch
from tandem import continuous, inputs, omarchy, perception
from tandem.eval.vm import __main__ as smoke
from tandem.eval.vm import boot, guest, host, window
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.workspaces import CASES, rescore_run


def test_omarchy_menu_shortcuts_are_specific_to_drive_and_the_installed_shell() -> None:
    with patch.object(Path, "is_file", return_value=True):
        prompt = continuous.build_system_prompt(mode="drive")
        assert "Super+Escape" in prompt and "Right opens a submenu" in prompt
        assert "Escape dismisses the whole menu" in prompt
        for mode in ("dry-run", "background"):
            assert "Super+Escape" not in continuous.build_system_prompt(mode=mode)
    with patch.object(Path, "is_file", return_value=False):
        assert "Super+Escape" not in continuous.build_system_prompt(mode="drive")


def test_launch_waits_for_exit_without_capturing_the_apps_stdout(tmp_path: Path) -> None:
    # A long-lived child inherits this descriptor. A pipe would keep communicate waiting.
    process = Mock(returncode=0, communicate=AsyncMock(return_value=(None, None)))
    launcher = tmp_path / "calculator.desktop"
    with (
        patch.object(inputs, "installed_apps", return_value={"calculator": launcher}),
        patch.object(asyncio, "create_subprocess_exec", return_value=process) as spawn,
    ):
        asyncio.run(inputs.open_target("Calculator", {}, [], KillSwitch()))
        spawn.assert_awaited_once_with("gio", "launch", str(launcher), stdin=None, stdout=asyncio.subprocess.DEVNULL)
        process.communicate.assert_awaited_once()
        process.returncode = 1
        with pytest.raises(RuntimeError, match="gio failed"):
            asyncio.run(omarchy.launch_app("gio", "launch", str(launcher)))


def test_large_serial_messages_survive_short_device_writes() -> None:
    class ShortWriter(io.BytesIO):
        def write(self, buffer) -> int:
            return super().write(buffer[:31])

    output = ShortWriter()
    stream = io.BufferedRWPair(io.BytesIO(), output)
    message = {"prompt": "desktop" * 4096, "lines": ["open", "done"]}
    send_message(stream, message)
    data = output.getvalue()
    assert read_message(io.BytesIO(data)) == message
    with pytest.raises(ConnectionError):
        read_message(io.BytesIO(data[:-1]))


def test_guest_exports_are_read_only_and_network_is_disabled(tmp_path: Path) -> None:
    with patch.object(boot, "build_initramfs"):
        args = boot.guest_command(tmp_path)
    assert args[args.index("-nic") + 1] == "none"
    exports = [args[i + 1] for i, value in enumerate(args) if value == "-virtfs"]
    assert len(exports) == 5
    assert all("readonly=on" in spec for spec in exports)


def test_guest_helpers_refuse_host_execution() -> None:
    with patch.object(Path, "is_file", return_value=False):
        with pytest.raises(RuntimeError, match="on the host"):
            asyncio.run(guest.prepare_desktop())
        with pytest.raises(RuntimeError, match="on the host"):
            asyncio.run(window.focus_window({"live": True, "text": "Hey Tandem, focus the terminal"}))


def test_continuous_request_respects_a_preexisting_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    as_brain_host(monkeypatch, "linux")
    request = {**CASES[-1].request(True), "stop": True}
    with (
        patch.object(guest, "require_guest"),
        patch.object(window, "require_guest"),
        patch.object(perception.ScreenWatcher, "start"),
        patch.object(perception.ScreenWatcher, "refresh_now"),
        patch.object(window.FocusPlanner, "stream_turn") as plan,
    ):
        trace = asyncio.run(guest.workspace_request(request))
    plan.assert_not_called()
    assert trace["outcome"] == "stopped" and not trace["steps"]


def test_unattended_navigation_declines_confirmation() -> None:
    client = omarchy.NavigationClient(
        omarchy.destination("Workspace 2"), KillSwitch(), True, window.decline_confirmation
    )
    event = {"type": "confirm.request", "data": {"confirm_id": "id", "summary": "open a window"}}
    with patch.object(client.session, "resolve") as resolve:
        asyncio.run(client.send(json.dumps(event)))
    resolve.assert_called_once_with("id", False)


def test_no_change_check_catches_a_delayed_switch(tmp_path: Path) -> None:
    blue = Image.new("RGB", (64, 48), "#153e70")
    red = Image.new("RGB", (64, 48), "#7c2846")
    path = tmp_path / "preview.png"
    with (
        patch.object(host, "read_display", side_effect=[blue, blue, red]),
        patch.object(host.time, "sleep"),
        patch.object(host.time, "monotonic", side_effect=[0, 0, 0.12, 0.24]),
    ):
        assert smoke.capture(Mock(), path, 1, unchanged=True) == 2
    with Image.open(path) as failed:
        assert failed.getpixel((0, 0)) == (124, 40, 70)


def test_correct_pixels_cannot_hide_a_conflicting_receipt() -> None:
    receipt = {"verified": True, "target": "Workspace 2"}
    assert not CASES[1].accepts({**receipt, "after": "Workspace 1"}, 2, True)
    assert not CASES[1].accepts({**receipt, "before": "Workspace 2"}, 2, True)
    step = {"line": 'open "tandem-two"', "posted": True, "verdict": "deny"}
    focus = {"outcome": "done", "image": True, "changed": True, "steps": [step]}
    assert not CASES[-1].accepts(focus, 2, True)


def test_rescore_rejects_truthy_strings_as_execution_mode(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text('{"live": "false"}')
    with pytest.raises(ValueError, match="live"):
        rescore_run(tmp_path)
