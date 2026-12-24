"""Build a deterministic SmartHub component archive from an explicit file list."""

import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = Path("custom_components/smarthub")
FILES = (
    "__init__.py",
    "api.py",
    "binary_sensor.py",
    "config_flow.py",
    "const.py",
    "coordinator.py",
    "exceptions.py",
    "history.py",
    "manifest.json",
    "readings.py",
    "sensor.py",
    "strings.json",
    "translations/en.json",
    "utils.py",
)


def build():
    """Check the module tree and localization before creating the archive."""
    files = {}
    for name in FILES:
        path = COMPONENT / name
        data = (ROOT / path).read_bytes()
        if path.suffix == ".py":
            compile(data, path.as_posix(), "exec")
        else:
            json.loads(data)
        files[path.as_posix()] = data
    strings = (COMPONENT / "strings.json").as_posix()
    if json.loads(files[strings]) != json.loads(
        files[(COMPONENT / "translations/en.json").as_posix()]
    ):
        raise ValueError(f"English translations out of sync with {strings}")
    manifest = json.loads(files[(COMPONENT / "manifest.json").as_posix()])
    if (
        manifest["domain"] != COMPONENT.name
        or "recorder" not in manifest["dependencies"]
    ):
        raise ValueError("Invalid integration metadata")
    files["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    out = ROOT / "dist" / f"smarthub-{manifest['version']}.zip"
    out.parent.mkdir(exist_ok=True)
    with ZipFile(out, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    with ZipFile(out) as archive:
        if {name: archive.read(name) for name in archive.namelist()} != files:
            raise ValueError("Archive verification failed")
    print(sha256(out.read_bytes()).hexdigest(), out.relative_to(ROOT))


if __name__ == "__main__":
    build()
