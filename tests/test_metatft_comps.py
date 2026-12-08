"""etl/metatft_comps.py 的離線測試（假資料，不需網路）。"""
from etl.metatft_comps import build_meta, place_stats

LOOKUP = {
    "units": [
        {"apiName": "DA_Jhin19", "name": "燼", "cost": 4, "role": "DA_Role_AttackSpecialist_Ammo"},
        {"apiName": "DA_Thresh19", "name": "瑟雷西", "cost": 4, "role": "DA_Role_MagicTank"},
        {"apiName": "DA_Mel19", "name": "梅爾", "cost": 3, "role": "DA_Role_MagicCaster"},
        {"apiName": "DA_Nasus19", "name": "納瑟斯", "cost": 1, "role": "DA_Role_AttackTank"},
    ],
    "traits": [{"apiName": "DA_Virtuosos19", "name": "古典樂"}, {"apiName": "DA_Jazz19", "name": "爵士樂"}],
    "items": [{"apiName": f"DA_Component_{x}", "name": x, "composition": []} for x in ("A", "B")] + [
        {"apiName": f"DA_{x}", "name": x, "composition": ["DA_Component_A", "DA_Component_B"]}
        for x in ("IE", "LW", "DB", "GS", "Garg", "SV", "CG", "BB")],
    "augments": [{"apiName": "DA_19_VirtuososCrown", "associatedTraits": ["DA_Virtuosos19"]},
                 {"apiName": "DA_19_JazzCrown", "associatedTraits": ["DA_Jazz19"]},
                 {"apiName": "DA_Other", "associatedTraits": []}],
    "_metadata": {"release": "test"},
}


def B(u, items, n, avg=4.0):
    return {"unit": u, "buildName": items, "num_items": 3, "count": n, "avg": avg}


DATA = {"results": {"data": {"tft_set": "TFTSet19", "cluster_details": {
    "1": {"units_string": "DA_Jhin19, DA_Thresh19, DA_Mel19, DA_Nasus19",
          "traits_string": "DA_Virtuosos19_2, DA_Jazz19_1, DA_Jhin19_UniqueTrait_1",
          "name": [{"name": "DA_Virtuosos19", "type": "trait"}, {"name": "DA_Jhin19", "type": "unit"}],
          "levelling": "Fast 8",
          "builds": [B("DA_Thresh19", ["DA_Garg", "DA_SV", "DA_CG"], 900),
                     B("DA_Jhin19", ["DA_IE", "DA_LW", "DA_DB"], 500),
                     B("DA_Jhin19", ["DA_IE", "DA_LW", "DA_GS"], 300),
                     B("DA_Mel19", ["DA_BB", "DA_IE", "DA_GS"], 100)]},
    "2": {"units_string": "DA_Nasus19", "traits_string": "", "name": [], "levelling": "lvl 6",
          "builds": [B("DA_Nasus19", ["DA_Garg", "DA_SV", "DA_CG"], 10)]},
}}}}
STATS = {"results": [{"cluster": "", "places": [800]},
                     {"cluster": "1", "places": [10, 10, 10, 10, 0, 0, 0, 0, 40]},
                     {"cluster": "2", "places": [0, 0, 0, 0, 0, 0, 0, 5, 5]}]}


def test_place_stats():
    assert place_stats([1, 1, 1, 1, 1, 1, 1, 1, 8]) == (4.5, 0.5, 8)
    assert place_stats([0] * 9) == (4.5, 0.5, 0)


def test_build_meta_from_metatft():
    meta = build_meta(DATA, STATS, LOOKUP, top=5, min_games=20)
    assert len(meta["comps"]) == 1                       # cluster 2 樣本不足
    c = meta["comps"][0]
    assert c["name"] == "古典樂 燼" and c["playstyle"] == "Fast 8" and c["carry_type"] == "AD"
    assert c["stats"] == {"pick_rate": 0.4, "avg_placement": 2.5, "top4_rate": 1.0, "games": 40}
    u = {x["unit_id"]: x for x in c["units"]}
    assert u["DA_Jhin19"]["role"] == "carry" and u["DA_Jhin19"]["priority"] == 1
    assert u["DA_Jhin19"]["bis_items"] == ["DA_IE", "DA_LW", "DA_DB"] and u["DA_Jhin19"]["alt_items"] == ["DA_GS"]
    assert u["DA_Mel19"]["role"] == "secondary_carry" and u["DA_Mel19"]["priority"] == 2
    assert u["DA_Thresh19"]["role"] == "tank" and u["DA_Thresh19"]["priority"] == 3
    assert u["DA_Nasus19"]["role"] == "tank" and "bis_items" not in u["DA_Nasus19"]
    # 只沾 1 層的爵士樂算羈絆，但不把它的海克斯列為推薦
    assert c["augments"] == {"bis_augments": ["DA_19_VirtuososCrown"],
                             "synergy_traits": ["DA_Virtuosos19", "DA_Jazz19"]}
    assert meta["item_recipes"]["DA_IE"] == ["DA_Component_A", "DA_Component_B"]


def test_reroll_style_detected():
    from core.models import Comp
    meta = build_meta(DATA, STATS, LOOKUP, top=5, min_games=1)
    c2 = next(c for c in meta["comps"] if c["comp_id"] == "metatft_2")
    assert c2["playstyle"] == "Reroll (lvl 6)" and Comp.from_dict(c2).style == "reroll"


def test_split_items_three_kinds():
    from etl.metatft_comps import split_items
    builds = [B("U", ["DA_IE", "DA_LW", "DA_Mosher19_Emblem"], 50), B("U", ["DA_IE", "DA_DB", "DA_GS"], 30)]
    glob = ["DA_IE", "DA_Hitmaker19_Emblem", "DA_Artifact_GoldCollector", "DA_RedBuff"]
    out = split_items(builds, glob)
    assert out["bis_items"] == ["DA_IE", "DA_LW", "DA_DB"]          # 徽章被拿掉，用下一件一般裝備補齊
    assert out["alt_items"] == ["DA_GS", "DA_RedBuff"]
    assert out["emblem_items"] == ["DA_Mosher19_Emblem", "DA_Hitmaker19_Emblem"]   # 陣容內出現的優先
    assert out["artifact_items"] == ["DA_Artifact_GoldCollector"]


def test_rank_filter_skips_clusters_without_rank_stats():
    """篩段位時，該段位沒有名次資料的陣容不能拿全段位數字充數。"""
    stats = {"results": [{"cluster": "", "places": [800]},
                         {"cluster": "1", "places": [10, 10, 10, 10, 0, 0, 0, 0, 40]}]}
    meta = build_meta(DATA, stats, LOOKUP, top=5, min_games=1, rank="master")
    assert [c["comp_id"] for c in meta["comps"]] == ["metatft_1"]
    assert meta["metadata"]["rank"] == "master" and "大師以上" in meta["metadata"]["rank_tier"]
    assert meta["metadata"]["rank_sample"] == 800


def test_fetch_url_has_rank_param(monkeypatch, tmp_path):
    import etl.metatft_comps as mc
    seen = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"results": []}'

    monkeypatch.setattr(mc, "RAW", tmp_path)
    monkeypatch.setattr(mc.urllib.request, "urlopen", lambda req, timeout: seen.append(req.full_url) or Resp())
    mc.fetch_json("comps_stats", rank="master")
    mc.fetch_json("comps_stats", rank="all")
    assert seen[0].endswith("&rank=CHALLENGER,GRANDMASTER,MASTER") and "rank=" not in seen[1]
    assert (tmp_path / "metatft_comps_stats_1100_master.json").exists()
