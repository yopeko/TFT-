"""etl/extract_augments.py 與 merge_augment_tags.py 的離線測試（用假資料，不需網路）。"""
import json

from etl.extract_augments import check_meta, extract, fill_desc, fnv1a_hash, write_outputs
from etl.merge_augment_tags import parse_reply, validate

FAKE = {
    "setData": [
        {"mutator": "TFTSet16", "number": 16, "champions": [], "traits": []},
        {"mutator": "TFTSet17", "number": 17,
         "champions": [{"apiName": "TFT17_Jhin"}],
         "traits": [{"apiName": "TFT17_Classical", "name": "古典"}]},
        {"mutator": "TFTTutorial", "number": 99, "champions": [], "traits": []},
        {"mutator": "TFTSet18", "number": 18, "name": "Set10",   # 復刻模式，不是當季
         "champions": [{"apiName": "DA_18_Ashe"}] * 5, "traits": []},
    ],
    "items": [
        {"apiName": "TFT17_Augment_ClassicalCrest", "name": "古典之冠", "desc": "獲得 @Gold@ 金幣與 @Bonus*100@% 攻速",
         "effects": {"Gold": 10, "Bonus": 0.15}, "associatedTraits": ["TFT17_Classical"]},
        {"apiName": "TFT_Augment_Generic", "name": "通用", "desc": "回復 @" + "HP@ 生命<br>%i:scaleAD%",
         "effects": {fnv1a_hash("HP"): 20.0}},
        {"apiName": "TFT16_Augment_Old", "name": "舊的", "desc": "x", "effects": {}},
        {"apiName": "TFT_Item_InfinityEdge", "name": "無盡之刃", "desc": "", "effects": {}},
        {"apiName": "TFT17_Augment_NoName", "name": "", "desc": "", "effects": {}},
    ],
}


def test_fill_desc_vars_multiplier_and_hash():
    assert fill_desc("獲得 @Gold@ 金幣與 @Bonus*100@%", {"Gold": 10, "Bonus": 0.15}) == "獲得 10 金幣與 15%"
    assert fill_desc("@HP@<br>%i:scaleAD%", {fnv1a_hash("HP"): 20.0}) == "20 攻擊力"
    assert fill_desc("@Missing@", {}) == "[Missing]"


def test_extract_filters_current_set():
    augs, traits, num = extract(FAKE)
    assert num == 17
    assert [a["id"] for a in augs] == ["TFT17_Augment_ClassicalCrest", "TFT_Augment_Generic"]
    assert augs[0]["traits"] == ["古典"] and augs[0]["desc"] == "獲得 10 金幣與 15% 攻速"
    assert [a["id"] for a in extract(FAKE, include_generic=False)[0]] == ["TFT17_Augment_ClassicalCrest"]
    assert [a["id"] for a in extract(FAKE, allow={"TFT_Augment_Generic"})[0]] == ["TFT_Augment_Generic"]


def test_write_outputs_batches(tmp_path):
    augs = [{"id": f"TFT17_Augment_{i}", "name": f"n{i}", "desc": "d", "trait_ids": [], "traits": [],
             "generic": False} for i in range(120)]
    files = write_outputs(augs, {}, tmp_path, batch=50)
    assert [len(json.loads(f.read_text(encoding="utf-8"))) for f in files] == [50, 50, 20]
    assert (tmp_path / "batches" / "batch_03.csv").exists()


def test_check_meta(tmp_path):
    p = tmp_path / "m.json"
    p.write_text(json.dumps({"components": ["TFT_Item_InfinityEdge"], "item_recipes": {},
                             "comps": [{"units": [{"unit_id": "TFT17_Jhin"}, {"unit_id": "TFT17_Nope"}],
                                        "augments": {"synergy_traits": ["TFT17_Classical"]}}]}), encoding="utf-8")
    assert check_meta(FAKE, p) == ["英雄 TFT17_Nope (None) 不在 CDragon 當季英雄"]


def test_merge_parse_and_validate():
    rows = parse_reply('好的：\n```json\n[{"id":"A","category":"tempo","comp_style":"Reroll","carry_type":"ap","traits":[]}]\n```')
    tag, err = validate(rows[0])
    assert err is None and tag["comp_style"] == "reroll" and tag["carry_type"] == "AP"
    assert validate({"id": "B", "category": "羈絆類"})[1] is not None


# ------------------------------------------------------------ MetaTFT 圖鑑 / OP.GG 評級

from etl.metatft_lookup import check_meta as mt_check_meta, extract_augments as mt_extract
from etl.metatft_lookup import fill_desc as mt_fill_desc, item_tables
from etl.opgg_augment_tiers import parse_tiers

LOOKUP = {
    "units": [{"apiName": "DA_Jhin19"}],
    "traits": [{"apiName": "DA_Virtuosos19", "name": "古典樂"}],
    "items": [
        {"apiName": "DA_Component_BFSword", "name": "暴風之劍", "composition": []},
        {"apiName": "DA_Component_SparringGloves", "name": "格鬥手套", "composition": []},
        {"apiName": "DA_InfinityEdge", "name": "無盡之刃",
         "composition": ["DA_Component_BFSword", "DA_Component_SparringGloves"]},
        {"apiName": "DA_InfinityEdgeRadiant", "name": "聖光無盡之刃", "composition": []},
    ],
    "augments": [
        {"apiName": "DA_19_VirtuososCrown", "name": "古典樂之冠", "rarity": "Prismatic",
         "desc": '獲得<TFTCurveTable row="Gold"/>金錢與<TFTCurveTable row="AS" format="percent"/>攻速\r\n<Rules>規則</>',
         "curveTable": {"Gold": [[1, 10]], "AS": [[1, 0.15]]}, "associatedTraits": ["DA_Virtuosos19"]},
        {"apiName": "DA_X_Override", "name": "覆寫", "desc": ""},
        {"apiName": "DA_NoName", "name": "", "desc": ""},
    ],
}


def test_metatft_fill_desc_curve_table():
    assert mt_fill_desc('<TFTCurveTable row="Gold"/>金 <TFTCurveTable row="AS" format="percent"/>',
                        {"Gold": [[1, 10]], "AS": [[1, 0.15]]}) == "10金 15%"
    assert mt_fill_desc('<TFTCurveTable row="Missing"/>', {}) == "[Missing]"


def test_metatft_extract_and_items():
    augs, tnames = mt_extract(LOOKUP)
    assert [a["id"] for a in augs] == ["DA_19_VirtuososCrown"]
    assert augs[0]["traits"] == ["古典樂"] and augs[0]["desc"] == "獲得10金錢與15%攻速 規則"
    comps, recipes, names = item_tables(LOOKUP)
    assert comps == ["DA_Component_BFSword", "DA_Component_SparringGloves"]
    assert recipes == {"DA_InfinityEdge": ["DA_Component_BFSword", "DA_Component_SparringGloves"]}
    assert names["DA_InfinityEdge"] == "無盡之刃" and "DA_InfinityEdgeRadiant" not in names


def test_metatft_check_meta(tmp_path):
    p = tmp_path / "meta.json"
    p.write_text(json.dumps({"comps": [{"units": [{"unit_id": "DA_Jhin19", "bis_items": ["DA_InfinityEdge"]},
                                                  {"unit_id": "DA_Nope19", "name": "x"}],
                                        "augments": {"synergy_traits": ["DA_Virtuosos19"],
                                                     "bis_augments": ["DA_Fake"]}}]}), encoding="utf-8")
    assert mt_check_meta(LOOKUP, p) == ["英雄 DA_Nope19 (x) 不在 MetaTFT 圖鑑", "海克斯 DA_Fake 不存在"]


def test_parse_opgg_tiers():
    html = ('<script>self.__next_f.push([1,"[{\\"key\\":\\"DA_19_AimHigh\\",\\"opTier\\":\\"B\\",'
            '\\"sourceVersion\\":\\"19.1b\\"},{\\"key\\":\\"DA_Op\\",\\"opTier\\":\\"OP\\",\\"sourceVersion\\":\\"19.1b\\"}]"])</script>')
    tiers, ver = parse_tiers(html)
    assert tiers == {"DA_19_AimHigh": "B", "DA_Op": "OP"} and ver == "19.1b"
