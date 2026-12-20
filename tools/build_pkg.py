#!/usr/bin/env python3
"""build/Suzuke.XDoGLine_Su.au2pkg.zip を生成・検証するスクリプト。

構成:
  package.ini
  package.txt                (CRLF 保証)
  Script/Suzuke.XDoGLine_Su/@XDoGLine_Su.anm2
  Script/Suzuke.XDoGLine_Su/README.md
"""

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build"
ZIP_PATH = BUILD_DIR / "Suzuke.XDoGLine_Su.au2pkg.zip"

AI_DISCLAIMER = (
    "本ソフトウェアの一部または全部はAIによって作成されています。"
    "問題や改善については私の責任感に従い誠実な対応をするつもりですが、"
    "私の能力を超えて対応不能なケースが生じうることをご理解ください。"
)

EXPECTED_INI = (
    "[package]\n"
    "id=Suzuke.XDoGLine_Su\n"
    "name=XDoGLine_Su\n"
    "information=XDoG・FDoG線画アニメーション効果 @XDoGLine_Su v1.0.0 by Suzuke\n"
)

ENTRIES = [
    ("package.ini", ROOT / "package.ini"),
    ("package.txt", ROOT / "package.txt"),
    ("Script/Suzuke.XDoGLine_Su/@XDoGLine_Su.anm2", ROOT / "@XDoGLine_Su.anm2"),
    ("Script/Suzuke.XDoGLine_Su/README.md", ROOT / "README.md"),
]


class BuildError(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise BuildError(msg)
    print(f"  OK: {msg}")


def to_crlf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").replace(b"\n", b"\r\n")


def has_bare_lf(data: bytes) -> bool:
    return re.search(rb"(?<!\r)\n", data) is not None


def load_sources():
    for arcname, path in ENTRIES:
        if not path.is_file():
            raise BuildError(f"必要なファイルがない: {path}")
    sources = {}
    for arcname, path in ENTRIES:
        sources[arcname] = path.read_bytes()

    ini_text = sources["package.ini"].decode("utf-8").replace("\r\n", "\n")
    check(
        ini_text == EXPECTED_INI,
        "package.ini の内容が仕様と一致 (id / name / information)",
    )

    txt = sources["package.txt"]
    txt_crlf = to_crlf(txt)
    check(not has_bare_lf(txt_crlf) and b"\r\n" in txt_crlf, "package.txt を CRLF に正規化")
    sources["package.txt"] = txt_crlf

    anm = sources["Script/Suzuke.XDoGLine_Su/@XDoGLine_Su.anm2"]
    check(not anm.startswith(b"\xef\xbb\xbf"), "anm2 は UTF-8 BOM なし")
    try:
        anm.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BuildError(f"anm2 が UTF-8 として読めない: {exc}")
    check(not has_bare_lf(anm) and b"\r\n" in anm, "anm2 は CRLF 改行")

    readme = sources["Script/Suzuke.XDoGLine_Su/README.md"]
    try:
        readme_text = readme.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BuildError(f"README.md が UTF-8 として読めない: {exc}")
    check(AI_DISCLAIMER in readme_text, "README.md に AI 関与の定型文が含まれる")

    return sources


def build_zip(sources):
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w") as zf:
        for arcname, _ in ENTRIES:
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, sources[arcname], compress_type=zipfile.ZIP_DEFLATED)
    check(ZIP_PATH.is_file() and ZIP_PATH.stat().st_size > 0, f"zip を生成: {ZIP_PATH}")


def verify_zip():
    expected_names = [arcname for arcname, _ in ENTRIES]
    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        bad = zf.testzip()
        check(bad is None, "zipfile.testzip() が None (CRC 整合性 OK)")
        names = zf.namelist()
        check(names == expected_names, "zip のエントリ構成が仕様と一致")
        for info in zf.infolist():
            check(
                not info.filename.startswith("./")
                and not info.filename.startswith("/")
                and "\\" not in info.filename,
                f"パスに ./ や \\ のプレフィックスがない: {info.filename}",
            )
            check(
                info.compress_type == zipfile.ZIP_DEFLATED,
                f"ZIP_DEFLATED で格納: {info.filename}",
            )

        ini = zf.read("package.ini").decode("utf-8").replace("\r\n", "\n")
        check(ini == EXPECTED_INI, "zip 内 package.ini の内容が一致")

        txt = zf.read("package.txt")
        check(
            not has_bare_lf(txt) and b"\r\n" in txt,
            "zip 内 package.txt が CRLF 改行のみ",
        )

        anm = zf.read("Script/Suzuke.XDoGLine_Su/@XDoGLine_Su.anm2")
        check(not anm.startswith(b"\xef\xbb\xbf"), "zip 内 anm2 は UTF-8 BOM なし")
        check(not has_bare_lf(anm) and b"\r\n" in anm, "zip 内 anm2 は CRLF 改行")
        try:
            anm.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BuildError(f"zip 内 anm2 が UTF-8 として読めない: {exc}")

        readme = zf.read("Script/Suzuke.XDoGLine_Su/README.md").decode("utf-8")
        check(AI_DISCLAIMER in readme, "zip 内 README.md に AI 関与の定型文が含まれる")


def main():
    print("[1] ソースファイル検証")
    sources = load_sources()
    print("[2] au2pkg 生成")
    build_zip(sources)
    print("[3] au2pkg 検証")
    verify_zip()
    print("")
    print(f"PASS: {ZIP_PATH} ({ZIP_PATH.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as exc:
        print("")
        print(f"FAIL: {exc}")
        sys.exit(1)
