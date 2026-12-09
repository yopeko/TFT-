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


# ------------------------------------------------------------ 對局校準

def T(tier, count, avg):
    return {"tier": tier, "count": count, "avg": avg}


def details(n=10000, avg=4.5):
    return {"overall": {"count": n, "avg": avg},
            "unit_stats": [
                {"unit": "DA_Jhin19", "tiers": [T(1, 1500, 6.0), T(2, 8000, 4.0), T(3, 100, 2.0)]},
                {"unit": "DA_Thresh19", "tiers": [T(1, 4000, 5.0), T(2, 5100, 4.0)]},       # 2 星 51%
                {"unit": "DA_Mel19", "tiers": [T(1, 4000, 5.0), T(2, 4900, 4.0)]},          # 2 星 49%
                {"unit": "DA_Nasus19", "tiers": [T(2, 9900, 4.4)]},                         # 沒到位只有 100 場
                {"unit": "DA_Other19", "tiers": [T(1, 3000, 4.5)]}],
            "rerolls": {"0": {"rerolls": 1, "matches": 10000}, "7": {"rerolls": 5000, "matches": 10000},
                        "8": {"rerolls": 250000, "matches": 10000}, "9": {"rerolls": 60000, "matches": 4000},
                        "10": {"rerolls": 1000, "matches": 500}},
            "levels": [{"stage": "", "round": "", "count": 5, "level": 4},
                       {"stage": "3", "round": "5", "count": 9000, "level": 7},
                       {"stage": "4", "round": "2", "count": 8000, "level": 8},
                       {"stage": "4", "round": "5", "count": 1500, "level": 8},
                       {"stage": "5", "round": "5", "count": 3000, "level": 9}]}


def test_comp_calib_typical_play():
    from etl.metatft_comps import comp_calib
    cal = comp_calib(details())
    assert cal["games"] == 10000
    assert cal["rolls"] == {"7": 0.5, "8": 25.0, "9": 6.0}       # 每場平均（沒升到 9 等的算 0 次）；太少的不列
    assert cal["level_at"] == {"7": "3-5", "8": "4-2"}           # 只有四成的人升到 9：不算一般節奏
    u = cal["units"]
    assert (u["DA_Jhin19"]["star"], u["DA_Jhin19"]["hit"], u["DA_Jhin19"]["on"]) == (2, 0.81, 0.96)
    hit_avg = (4.0 * 8000 + 2.0 * 100) / 8100
    assert u["DA_Jhin19"]["gap"] == round((4.5 * 10000 - hit_avg * 8100) / 1900 - hit_avg, 2)    # 沒出場也算沒到位
    assert u["DA_Thresh19"]["star"] == 2 and u["DA_Mel19"]["star"] == 1          # 過半數才算目標
    assert u["DA_Mel19"]["hit"] == 0.89 and u["DA_Mel19"]["gap"] > 0
    assert u["DA_Nasus19"]["star"] == 2 and u["DA_Nasus19"]["gap"] is None       # 沒到位的樣本太少，不給落差
    assert u["DA_Other19"]["star"] == 0 and u["DA_Other19"]["gap"] is None       # 出場三成
    assert set(comp_calib(details(), {"DA_Jhin19"})["units"]) == {"DA_Jhin19"}
    assert comp_calib(details(n=500)) is None                    # 樣本太少不校準
    assert comp_calib({**details(), "rerolls": {}}) is None and comp_calib({**details(), "levels": []}) is None


def test_shrink_calib_empirical_bayes():
    from etl.metatft_comps import shrink_calib
    flat, good, bad = [125] * 8, [200, 170, 150, 130, 120, 100, 80, 50], [50, 80, 100, 120, 130, 150, 170, 200]
    mk = lambda *rows: {"results": [{"cluster": "", "places": [9999]}]
                        + [{"cluster": str(i), "places": [*r, sum(r)]} for i, r in enumerate(rows)]}
    assert shrink_calib(mk(*[good, bad] * 3)) == {}                              # 陣容太少
    assert shrink_calib(mk(*[flat] * 10)) == {}                                  # 量不出陣容之間的差異
    a_bit_good, a_bit_bad = [135, 130, 128, 126, 124, 122, 120, 115], [115, 120, 122, 124, 126, 128, 130, 135]
    strong = shrink_calib(mk(*[good, bad] * 5))                                  # 平均名次 3.67 對 5.33
    mild = shrink_calib(mk(*[a_bit_good, a_bit_bad] * 5))                        # 4.40 對 4.60
    assert strong["prior_place"] == mild["prior_place"] == 4.5 and strong["shrink_comps"] == 10
    assert strong["shrink_k"] == 50 and 300 < mild["shrink_k"] < 1000            # 陣容之間差異越小，越不信單一陣容的平均
    tiny = [[x // 50 for x in r] for r in [good, bad] * 5]                       # 每套只有 20 場：不夠格
    assert shrink_calib(mk(*tiny)) == {}


def test_attach_calib_and_meta_fields():
    from etl.metatft_comps import attach_calib
    meta = build_meta(DATA, STATS, LOOKUP, top=5, min_games=20)
    assert "shrink_k" not in meta["calib"] and "source" in meta["calib"]         # 只有兩套陣容：收縮用預設值
    assert attach_calib(meta, {"1": details()}) == 1
    c = meta["comps"][0]
    assert set(c["calib"]["units"]) == {"DA_Jhin19", "DA_Thresh19", "DA_Mel19", "DA_Nasus19"}    # 只留這套的英雄
    assert meta["calib"]["comps"] == 1 and meta["calib"]["games"] == 10000
    assert attach_calib(meta, {}) == 0 and "calib" not in meta["comps"][0]       # 沒有明細：不掛，預估退回規則


def test_fetch_details_survives_failures(monkeypatch, tmp_path):
    import json
    import etl.metatft_comps as mc

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"results": {**details(), "builds": ["很大一包用不到的"]}}).encode()

    def urlopen(req, timeout):
        if "comp=2&" in req.full_url:
            raise OSError("boom")
        assert "cluster_id=430" in req.full_url
        return Resp()

    monkeypatch.setattr(mc, "RAW", tmp_path)
    monkeypatch.setattr(mc.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(mc.time, "sleep", lambda s: None)
    cache = tmp_path / "metatft_comp_details_1100.json"
    assert set(mc.fetch_details(["1", "2"], 430)) == {"1"}                       # 抓不到又沒快取：略過那一套
    assert "builds" not in json.loads(cache.read_text(encoding="utf-8"))["1"]    # 快取只留用得到的欄位
    cache.write_text(json.dumps({"1": {"old": 1}, "2": {"old": 2}}), encoding="utf-8")
    got = mc.fetch_details(["1", "2"], 430)
    assert got["2"] == {"old": 2} and "overall" in got["1"]                      # 抓不到的沿用上次的
    assert mc.fetch_details(["2", "3"], 430, offline=True) == {"2": {"old": 2}}  # 離線只讀快取


def test_main_writes_output_even_if_details_break(monkeypatch, tmp_path):
    import json
    import etl.metatft_comps as mc
    monkeypatch.setattr(mc, "load_lookup", lambda path=None: LOOKUP)
    monkeypatch.setattr(mc, "fetch_json", lambda ep, *a, **k: {"comps_data": DATA, "comps_stats": STATS}.get(ep, {}))
    out = tmp_path / "meta.json"

    def broken(*a, **k):
        raise RuntimeError("details down")

    monkeypatch.setattr(mc, "fetch_details", broken)
    assert mc.main(["--out", str(out), "--rank", "all", "--min-games", "20"]) == 0
    meta = json.loads(out.read_text(encoding="utf-8"))
    assert meta["comps"] and all("calib" not in c for c in meta["comps"]) and meta["calib"]["comps"] == 0
    monkeypatch.setattr(mc, "fetch_details", lambda clusters, cluster_id, queue, offline: {"1": details()})
    assert mc.main(["--out", str(out), "--rank", "all", "--min-games", "20"]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["comps"][0]["calib"]["rolls"]["8"] == 25.0
