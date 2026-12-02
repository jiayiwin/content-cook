"""字体集合挑字面（storyvideo.fontfaces）：简体字面不在第 0 个时，Pillow 取对的序号、drawtext 用抽出来的单字面文件。"""

from __future__ import annotations

from pathlib import Path

import pytest

from storyvideo import fontfaces

fontTools = pytest.importorskip("fontTools")


def _tiny_font(family: str, style: str = "Regular"):
    """一个只有 .notdef 和「A」两个空字形的最小字体：够 FreeType 读出家族名。"""

    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    builder = FontBuilder(unitsPerEm=1000, isTTF=True)
    builder.setupGlyphOrder([".notdef", "A"])
    builder.setupCharacterMap({0x41: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((500, 0))
    pen.lineTo((500, 700))
    pen.closePath()
    glyph = pen.glyph()
    builder.setupGlyf({".notdef": glyph, "A": glyph})
    builder.setupHorizontalMetrics({".notdef": (600, 0), "A": (600, 0)})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": family, "styleName": style})
    builder.setupOS2()
    builder.setupPost()
    return builder.font


def _collection(path: Path, names: list[tuple[str, str]]) -> Path:
    from fontTools.ttLib import TTCollection

    collection = TTCollection()
    collection.fonts = [_tiny_font(family, style) for family, style in names]
    collection.save(str(path))
    return path


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(fontfaces, "_cache_root", lambda: tmp_path / "cache")
    fontfaces._faces.cache_clear()
    yield
    fontfaces._faces.cache_clear()


def test_simplified_face_is_picked_when_it_is_not_first(tmp_path):
    ttc = _collection(tmp_path / "demo.ttc", [("Demo Sans CJK JP", "Regular"), ("Demo Sans CJK KR", "Regular"),
                                             ("Demo Sans CJK SC", "Regular"), ("Demo Sans CJK TC", "Regular")])
    assert [family for family, _ in fontfaces.faces(ttc)] == ["Demo Sans CJK JP", "Demo Sans CJK KR", "Demo Sans CJK SC", "Demo Sans CJK TC"]
    assert fontfaces.face_index(ttc) == 2
    assert fontfaces.load_font(ttc, 20).getname() == ("Demo Sans CJK SC", "Regular")


def test_regular_weight_wins_among_simplified_faces(tmp_path):
    ttc = _collection(tmp_path / "weights.ttc", [("Demo HK", "Regular"), ("Demo SC", "Light"), ("Demo SC", "Regular")])
    assert fontfaces.face_index(ttc) == 2


def test_collections_without_a_simplified_name_keep_face_zero(tmp_path):
    # 微软雅黑 / 宋体这一类：两个字面都是简体，但名字里没有 SC——不能因为没认出来就换字面
    ttc = _collection(tmp_path / "plain.ttc", [("Demo YaHei", "Regular"), ("Demo YaHei UI", "Regular")])
    assert fontfaces.face_index(ttc) == 0
    assert fontfaces.drawtext_font(ttc) == ttc


def test_first_face_already_simplified_is_left_alone(tmp_path):
    ttc = _collection(tmp_path / "first.ttc", [("Demo SC", "Bold"), ("Demo SC", "Regular"), ("Demo TC", "Regular")])
    assert fontfaces.face_index(ttc) == 0


def test_family_names_that_merely_contain_the_letters_do_not_match(tmp_path):
    ttc = _collection(tmp_path / "script.ttc", [("Demo Mono", "Regular"), ("Demo Script", "Regular"), ("Demo Scale", "Regular")])
    assert fontfaces.face_index(ttc) == 0


def test_single_face_files_and_missing_files_are_not_collections(tmp_path):
    single = tmp_path / "single.ttf"
    _tiny_font("Demo Sans SC").save(str(single))
    assert fontfaces.faces(single) == ()
    assert fontfaces.face_index(single) == 0
    assert fontfaces.drawtext_font(single) == single
    assert fontfaces.face_index(tmp_path / "nope.ttc") == 0


def test_drawtext_gets_an_extracted_single_face_file(tmp_path):
    from PIL import ImageFont

    ttc = _collection(tmp_path / "demo.ttc", [("Demo Sans CJK JP", "Regular"), ("Demo Sans CJK SC", "Regular")])
    extracted = fontfaces.drawtext_font(ttc)
    assert extracted != ttc and extracted.is_file()
    assert extracted.parent == tmp_path / "cache"
    # 抽出来的文件第 0 个字面就是简体那个：drawtext 不指定序号也画对
    assert ImageFont.truetype(str(extracted), 20).getname() == ("Demo Sans CJK SC", "Regular")
    assert not list(extracted.parent.glob("*.part"))
    # 第二次直接用缓存，不重写
    stamp = extracted.stat().st_mtime_ns
    assert fontfaces.drawtext_font(ttc) == extracted
    assert extracted.stat().st_mtime_ns == stamp


def test_replaced_collection_gets_a_fresh_extraction(tmp_path):
    ttc = _collection(tmp_path / "demo.ttc", [("Demo JP", "Regular"), ("Demo SC", "Regular")])
    first = fontfaces.drawtext_font(ttc)
    _collection(ttc, [("Other JP", "Regular"), ("Other KR", "Regular"), ("Other SC", "Regular")])
    second = fontfaces.drawtext_font(ttc)
    assert second != first
    from PIL import ImageFont

    assert ImageFont.truetype(str(second), 20).getname()[0] == "Other SC"


def test_without_fonttools_the_collection_is_used_as_before(tmp_path, monkeypatch, caplog):
    import builtins

    ttc = _collection(tmp_path / "demo.ttc", [("Demo JP", "Regular"), ("Demo SC", "Regular")])
    real_import = builtins.__import__

    def no_fonttools(name, *args, **kwargs):
        if name.startswith("fontTools"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_fonttools)
    with caplog.at_level("WARNING", logger="storyvideo.fontfaces"):
        assert fontfaces.drawtext_font(ttc) == ttc
    assert "fonttools" in caplog.text


def test_subtitle_font_choice_goes_through_face_selection(tmp_path):
    from storyvideo.assembly import _choose_font

    ttc = _collection(tmp_path / "demo.ttc", [("Demo JP", "Regular"), ("Demo SC", "Regular")])
    chosen = _choose_font({"subtitle": {"font_path": str(ttc)}}, None)
    assert chosen != ttc.resolve() and chosen.suffix == ".otf"
    plain = _collection(tmp_path / "plain.ttc", [("Demo YaHei", "Regular"), ("Demo YaHei UI", "Regular")])
    assert _choose_font({"subtitle": {"font_path": str(plain)}}, None) == plain.resolve()
