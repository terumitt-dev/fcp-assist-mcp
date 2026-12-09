from __future__ import annotations

import glob
import shutil
import subprocess
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    """許可フォルダ。サンプルを複製して置き、FCP_PROJECTS_DIR に設定する。"""
    root = tmp_path / "projects"
    root.mkdir()
    for f in FIXTURES.glob("*.fcpxml"):
        shutil.copy(f, root / f.name)
    monkeypatch.setenv("FCP_PROJECTS_DIR", str(root.resolve()))
    return root.resolve()


@pytest.fixture(scope="session")
def dtd_validator(tmp_path_factory):
    """FCP 内蔵の DTD で FCPXML を検証する関数。FCP や xmllint が無い環境ではスキップ。

    DTD は Apple のファイルなので repo には入れず、実行時に FCP から一時フォルダへ複製する
    (xmllint は空白を含むパスの DTD を開けないため)。
    """
    if shutil.which("xmllint") is None:
        pytest.skip("xmllint がありません")
    pattern = (
        "/Applications/Final Cut Pro*.app/Contents/Frameworks/"
        "Interchange.framework/Versions/A/Resources/FCPXMLv*.dtd"
    )
    found = {Path(p).name: Path(p) for p in glob.glob(pattern)}
    if not found:
        pytest.skip("FCP 内蔵の DTD が見つかりません")
    work = tmp_path_factory.mktemp("dtd")

    def validate(xml_path: Path, version: str) -> None:
        name = f"FCPXMLv{version.replace('.', '_')}.dtd"
        if name not in found:
            pytest.skip(f"DTD {name} が見つかりません")
        dtd = work / name
        if not dtd.exists():
            shutil.copy(found[name], dtd)
        result = subprocess.run(  # noqa: S603
            ["xmllint", "--noout", "--dtdvalid", str(dtd), str(xml_path)],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    return validate
