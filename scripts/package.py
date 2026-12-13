"""Create an offline review archive without workstation data."""

import hashlib
import json
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
build = root / "dist/ScanImageCrop"
archive = root / "dist/ScanImageCrop-2.1-win-x64.zip"
prefix = Path("ScanImageCrop")
files = [
    p
    for p in build.iterdir()
    if p.is_file() and p.suffix.lower() in (".exe", ".dll", ".json", ".txt", ".md")
]
for name in (
    "engine",
    "runtime",
    "licenses",
    "models",
    "docs",
    "cs",
    "de",
    "es",
    "fr",
    "it",
    "ja",
    "ko",
    "pl",
    "pt-BR",
    "ru",
    "tr",
    "zh-Hans",
    "zh-Hant",
):
    for p in (build / name).rglob("*"):
        if (
            p.is_file()
            and (name != "docs" or p.name == "V2.1验收记录.md")
            and "__pycache__" not in p.parts
            and p.suffix.lower() not in (".pyc", ".log", ".db", ".sqlite")
        ):
            files.append(p)
with zipfile.ZipFile(archive, "x", allowZip64=True) as z:
    for p in sorted(files):
        if not p.resolve().is_relative_to(build.resolve()):
            raise ValueError(p)
        rel = p.relative_to(build)
        if rel.parts[0] == "models" and rel.as_posix() != "models/manifest.json":
            manifest = json.loads((build / "models/manifest.json").read_text("utf-8-sig"))
            if rel.relative_to("models").as_posix() not in {e["file"] for e in manifest["files"]}:
                continue
        method = zipfile.ZIP_STORED if p.suffix == ".gguf" else zipfile.ZIP_DEFLATED
        z.write(p, (prefix / rel).as_posix(), compress_type=method, compresslevel=1)
    z.writestr(
        "ScanImageCrop/config/settings.json",
        json.dumps({"schema_version": 4}),
    )
with zipfile.ZipFile(archive) as z:
    bad = z.testzip()
    if bad:
        raise ValueError(bad)
    for path in z.namelist():
        assert not set(Path(path).parts[:2]).intersection(
            {"data", "cache", "logs", "fixtures", "experiments"}
        )
    print(len(z.namelist()), "files verified")
with archive.open("rb") as f:
    sha = hashlib.file_digest(f, "sha256").hexdigest()
archive.with_suffix(".zip.sha256").write_text(sha + "  " + archive.name + "\n", "ascii")
print(archive, archive.stat().st_size, sha)
