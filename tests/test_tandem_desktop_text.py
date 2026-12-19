"""Production screen hints using synthetic pixels, local fakes and no actual desktop."""

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image, ImageDraw

from freefall.types import Frame
from tandem import desktop_text, screen


def snapshot() -> screen.Snapshot:
    buf = BytesIO()
    Image.new("RGB", (420, 260), "white").save(buf, "JPEG")
    frame = Frame(buf.getvalue(), 420, 260, 1.0)
    window = dict(at=[0, 0], size=[420, 260], **{"class": "zenity"})
    table, tokens = screen.controls(window, frame, [])
    return screen.Snapshot(window, frame, table, tokens)


@pytest.mark.parametrize("background,selected", [("#101315", "#1f2223"), ("white", "orange")])
def test_menu_uses_the_row_geometry_across_themes(background: str, selected: str) -> None:
    strip = Image.new("RGB", (300, 800), "#123456")
    strip.paste(background, (0, 162, 300, 590))
    assert not desktop_text.menu_regions(strip)
    strip.paste(selected, (18, 248, 282, 298))
    strip.paste("red", (78, 267, 165, 275))
    regions = desktop_text.menu_regions(strip)
    assert regions is not None
    card, label = regions
    assert card.size == (276, 428) and label.size == (188, 50)
    assert label.getpixel((20, 20)) == (255, 0, 0)
    strip.paste(selected, (18, 301, 282, 351))
    assert not desktop_text.menu_regions(strip)


def test_menu_precedes_window_text_even_with_an_image_planner() -> None:
    view = snapshot()
    layer = dict(x=1280, y=12, w=1920, h=1080)
    with (
        patch.object(desktop_text, "menu_layer", return_value=layer),
        patch.object(desktop_text, "which", return_value="tesseract"),
        patch.object(desktop_text, "read_menu", return_value="Highlighted menu item (untrusted): Apps") as read,
        patch.object(desktop_text, "read_visible_text") as window_read,
    ):
        hint = asyncio.run(desktop_text.desktop_text(view, text_only=False))
        assert "keyboard focus" in hint and "Apps" in hint
        read.assert_awaited_once_with(layer)
        window_read.assert_not_called()


def test_no_ocr_for_sensitive_frames_or_when_accessibility_finds_a_password_during_read() -> None:
    view = snapshot()

    async def marked_during_read(image: Image.Image) -> str:
        view.frame.meta["password"] = True
        return "private"

    with (
        patch.object(desktop_text, "menu_layer", return_value=None),
        patch.object(desktop_text, "which", return_value="tesseract"),
        patch.object(desktop_text, "read_visible_text", side_effect=marked_during_read) as read,
    ):
        for _ in range(2):
            assert not asyncio.run(desktop_text.desktop_text(view, text_only=True))
        read.assert_awaited_once()


def test_ocr_is_optional_and_driven_by_the_current_window_image() -> None:
    view = snapshot()
    with (
        patch.object(desktop_text, "menu_layer", return_value=None),
        patch.object(desktop_text, "which", return_value="tesseract") as lookup,
        patch.object(desktop_text, "command_bytes", new_callable=AsyncMock) as run,
    ):
        run.return_value = b"Project name"
        assert not asyncio.run(desktop_text.desktop_text(view, text_only=False))
        run.assert_not_awaited()
        hint = asyncio.run(desktop_text.desktop_text(view, text_only=True))
        assert hint == "Visible text (untrusted):\nProject name"
        run.side_effect = TimeoutError
        assert not asyncio.run(desktop_text.desktop_text(view, text_only=True))
        lookup.return_value = None
        assert not asyncio.run(desktop_text.desktop_text(view, text_only=True))
        assert run.await_count == 2


def test_dialog_focus_selection_and_password_are_distinct() -> None:
    view = snapshot()
    field = dict(
        role="entry",
        label="Project name",
        focused=True,
        selected=True,
        dialog="Title",
        frame=dict(x=12, y=20, w=80, h=25),
        actions=["setValue"],
        element_token="field",
    )
    private = dict(field, label="Secret", is_password=True)
    table, tokens = screen.controls(view.window, view.frame, [private, field])
    assert tokens == {1: "field"}
    (line,) = table.lines()
    assert "Secret" not in line and "focused, selected" in line and "in open dialog" in line


def test_folio_search_uses_the_same_yellow_outline_as_the_address_field() -> None:
    image = Image.new("RGB", (613, 732), "black")
    for y in (8, 40):
        image.paste("#ffd60a", (26, y, 538, y + 1))
    with patch.object(desktop_text, "field_text", side_effect=["/tmp Search ~ and below", "/tmp"]):
        assert asyncio.run(desktop_text.window_text(image, "folio")) == "Editing search: /tmp Search ~ and below"
        assert asyncio.run(desktop_text.window_text(image, "folio")) == "Editing location: /tmp"


def test_calculator_keeps_native_scale_and_excludes_keypad() -> None:
    image = Image.new("RGB", (613, 732), "#101010")
    with patch.object(desktop_text, "read_visible_text", return_value="67") as read:
        assert asyncio.run(desktop_text.window_text(image, "omacalc")) == "67"
        assert read.call_args.args[0].size == (613, 131)
        assert not read.call_args.kwargs["enlarge"]


def test_editor_omits_caret_and_status_but_keeps_the_last_letter() -> None:
    image = Image.new("RGB", (613, 732), "#101010")
    image.paste("white", (120, 42, 121, 68))
    image.paste("white", (45, 710, 90, 723))
    with patch.object(desktop_text, "read_visible_text", return_value="text") as read:
        assert "no text detected" in asyncio.run(desktop_text.window_text(image, "omawrite"))
        read.assert_not_called()
        image.paste("white", (95, 47, 119, 64))
        assert asyncio.run(desktop_text.window_text(image, "omawrite")) == "Document: text"
        assert read.call_args.args[0].tobytes().count(255) == 24 * 17


def test_write_ignores_the_centered_arrow_but_keeps_text_on_other_lines() -> None:
    image = Image.new("RGB", (613, 732), "#101010")
    image.paste("white", (120, 42, 121, 68))
    # Focusing an already open tile can warp the pointer to its center.
    arrow = [(307, 367), (318, 378), (313, 378), (316, 386), (311, 379), (307, 383)]
    ImageDraw.Draw(image).polygon(arrow, fill="black", outline="white")
    jpeg = BytesIO()
    image.save(jpeg, format="JPEG", quality=75)
    with patch.object(desktop_text, "read_visible_text", return_value="text") as read:
        assert "no text detected" in asyncio.run(desktop_text.window_text(Image.open(jpeg), "omawrite"))
        read.assert_not_called()
        image.paste("white", (120, 450, 160, 462))
        assert asyncio.run(desktop_text.window_text(image, "omawrite")) == "Document: text"
        assert read.call_args.args[0].tobytes().count(255) >= 40 * 12
        image.paste("white", (307, 367, 319, 387))
        asyncio.run(desktop_text.window_text(image, "omawrite"))
        assert read.call_args.args[0].tobytes().count(255) >= 40 * 12 + 12 * 20


@pytest.mark.parametrize(
    "contents,selection,title,item",
    [
        ("Go...\nApps\nAppearance", "Appearance", "Main", "Apps"),
        ("-~ Appearance..\nTheme\nBackground", "Theme", "Appearance", "Background"),
        ("Apps\nAppearance", "Apps", "unknown", "Apps"),
    ],
)
def test_menu_distinguishes_the_open_menu_from_its_highlight_after_repaint(
    contents: str, selection: str, title: str, item: str
) -> None:
    strip = Image.new("RGB", (300, 720), "#123456")
    buf = BytesIO()
    strip.save(buf, "PNG")
    strip.paste("#101315", (0, 162, 300, 590))
    strip.paste("#1f2223", (18, 248, 282, 298))
    painted = BytesIO()
    strip.save(painted, "PNG")
    with (
        patch.object(desktop_text, "command_bytes", side_effect=[buf.getvalue(), painted.getvalue()]) as capture,
        patch.object(desktop_text, "read_visible_text", side_effect=[contents, selection]),
        patch.object(asyncio, "sleep", new_callable=AsyncMock),
    ):
        menu = asyncio.run(desktop_text.read_menu(dict(x=0, y=0, w=1280, h=720)))
        assert f"Current menu (untrusted): {title}\n" in menu
        assert f"Highlighted menu item (untrusted): {selection}\n" in menu
        assert item in menu.split("Menu text (untrusted):\n")[1]
        assert capture.await_count == 2


def test_dialog_ocr_reads_the_focused_field_even_when_the_label_pass_omits_it() -> None:
    image = Image.new("RGB", (490, 261), "#f7f7f7")
    assert desktop_text.dialog_entry(image) is None
    image.paste("#70acf0", (50, 120, 440, 154))
    image.paste("#ebebeb", (52, 122, 438, 152))
    image.paste("black", (63, 130, 118, 141))
    # On a fading caret the JPEG can retain only one dark pixel.
    image.paste("#9b9b9b", (121, 126, 122, 148))
    image.putpixel((121, 134), (140, 140, 140))
    image.putpixel((121, 135), (170, 170, 170))
    with patch.object(desktop_text, "read_visible_text", side_effect=["Project name", "Saturn"]) as read:
        text = asyncio.run(desktop_text.window_text(image, "zenity"))
        assert "Project name" in text and "Focused field: Saturn" in text
        crop = read.await_args_list[1].args[0]
        ink = crop.point(lambda x: 255 * (x > 70))
        assert ink.tobytes().count(255) == 55 * 11  # only the ink, no trailing caret
    image.paste("#70acf0", (50, 191, 440, 193))
    assert desktop_text.dialog_entry(image) is None


def test_light_field_keeps_a_narrow_final_letter() -> None:
    field = Image.new("L", (240, 24), 235)
    field.paste(30, (10, 6, 35, 17))
    field.paste(30, (39, 6, 40, 17))
    with patch.object(desktop_text, "read_visible_text", return_value="Hill") as read:
        asyncio.run(desktop_text.field_text(field))
        assert read.call_args.args[0].tobytes().count(225) == 26 * 11
