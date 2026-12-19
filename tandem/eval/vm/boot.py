"""Boot a diskless Omarchy guest using the installed kernel and packages."""

import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

KERNEL = platform.release()


def check_host(*, shell: bool = False, conversations: bool = False) -> None:
    """Report missing Omarchy host requirements before starting QEMU."""
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("Run with the project virtual environment's Python")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("Read/write access to /dev/kvm is required")
    required = [
        Path(f"/usr/lib/modules/{KERNEL}/vmlinuz"),
        Path("/usr/share/omarchy/default/hypr/bootstrap.lua"),
        Path("/usr/lib/systemd/systemd-udevd"),
        Path(sys.base_prefix) / "bin/python3",
        *(
            Path("/usr/bin") / name
            for name in (
                "Hyprland",
                "start-hyprland",
                "hyprctl",
                "grim",
                "foot",
                "seatd",
                "dbus-run-session",
                "qemu-system-x86_64",
                "bsdtar",
                "modprobe",
                "zstd",
            )
        ),
    ]
    if conversations:
        required.extend(Path("/usr/bin") / tool for tool in ("omawrite", "folio", "zenity"))
    if shell or conversations:
        required.extend(
            Path("/usr/bin") / tool
            for tool in ("quickshell", "wtype", "ydotool", "ydotoold", "gio", "omacalc", "tesseract")
        )
        required.extend(
            (
                Path("/usr/share/omarchy/shell/shell.qml"),
                Path("/usr/share/applications/omacalc.desktop"),
                Path("/usr/share/tessdata/eng.traineddata"),
            )
        )
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing VM prerequisites: " + ", ".join(missing))


def build_initramfs(root: Path, archive: Path) -> None:
    """Pack just enough userspace to mount the read-only package tree."""
    for folder in (
        "dev",
        "proc",
        "sys",
        "run",
        "tmp",
        "usr",
        "etc",
        "var",
        "home",
        "python",
        "packages",
        "project",
        "bin",
        "lib",
        "lib64",
    ):
        (root / folder).mkdir(parents=True)
    (root / "usr/lib").symlink_to("../lib")
    for program in ("bash", "mount", "insmod"):
        binary = Path("/usr/bin") / program
        shutil.copy(binary, root / "bin" / program)
        (root / "bin" / program).chmod(0o755)
        libraries = subprocess.check_output(["ldd", binary], text=True)
        for library in re.findall(r"/[^ ]+\.so[.0-9]*", libraries):
            shutil.copy(library, root / "lib" / Path(library).name)
    (root / "lib64/ld-linux-x86-64.so.2").symlink_to("../lib/ld-linux-x86-64.so.2")
    # Preserve dependency order and load shared modules once.
    modules = {}
    for driver in ("9p", "9pnet_virtio", "bochs", "virtio_input", "virtio_console", "uinput"):
        deps = subprocess.check_output(["modprobe", "--show-depends", driver], text=True)
        for line in deps.splitlines():
            if line.startswith("insmod "):
                modules[line.split()[1]] = None
    for i, module in enumerate(modules):
        with (root / f"{i:03}.ko").open("wb") as out:
            subprocess.run(["zstd", "-dc", module], stdout=out, check=True)
    shutil.copy(Path(__file__).with_name("init"), root / "init")
    shutil.copy("/etc/fonts/fonts.conf", root / "etc")
    with archive.open("wb") as out:
        subprocess.run(["bsdtar", "--format=newc", "-cf", "-", "."], cwd=root, stdout=out, check=True)


def guest_command(work: Path) -> list[str]:
    """Expose only system packages, Python, and the two source directories."""
    archive = work / "init.cpio"
    build_initramfs(work / "root", archive)
    args = [
        "qemu-system-x86_64",
        "-enable-kvm",
        "-cpu",
        "host",
        "-m",
        "3072",
        "-smp",
        "4",
        "-no-reboot",
        "-nic",
        "none",
        "-display",
        "none",
        "-vga",
        "none",
        "-device",
        "VGA",
        "-device",
        "virtio-keyboard-pci",
        "-kernel",
        f"/usr/lib/modules/{KERNEL}/vmlinuz",
        "-initrd",
        str(archive),
        "-append",
        "console=ttyS0 quiet panic=1",
        "-serial",
        "stdio",
        "-chardev",
        f"socket,id=events,path={work}/events,server=on,wait=on",
        "-device",
        "virtio-serial-pci",
        "-device",
        "virtserialport,chardev=events,name=tandem",
        "-qmp",
        f"unix:{work}/qmp,server=on,wait=off",
    ]
    project = Path(__file__).resolve().parents[3]
    for tag, path in {
        "usr": Path("/usr"),
        "python": Path(sys.base_prefix).resolve(),
        "packages": Path(sysconfig.get_path("purelib")),
        "tandem": project / "tandem",
        "freefall": project / "src/freefall",
    }.items():
        args.extend(["-virtfs", f"local,path={path},mount_tag={tag},security_model=none,readonly=on"])
    return args
