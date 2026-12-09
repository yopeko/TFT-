"""快速試跑：python demo.py
用一組範例局內狀態算出 Top 3 推薦，並印出給 LLM 的結構化輸出。"""
import json
from collections import Counter
from pathlib import Path

from core.matcher import STATUS_ZH, rank_comps, reach_note, survive_note, to_llm_context
from core.models import MetaDB, PlayerState

ROOT = Path(__file__).parent
db = MetaDB.load(ROOT / "data/daily_meta.json", ROOT / "data/augment_tags.json",
                 ROOT / "data/augment_tiers.json", ROOT / "data/augments/augments_all.json")
I = lambda s: "DA_" + s
C = lambda s: "DA_Component_" + s
state = PlayerState(
    loose_components=Counter({C("BFSword"): 1, C("SparringGloves"): 1, C("ChainVest"): 1, C("NegatronCloak"): 1,
                              C("FryingPan"): 1}),
    completed_items=[I("LastWhisper"), "DA_Artifact_GoldCollector"],
    augments=["DA_19_VirtuososCrown"],   # 範例：已選古典樂之冠
    stage="3-2", level=6, gold=30, hp=72,
)
results = rank_comps(db, state)
for r in results[:3]:
    pct = lambda p: "—" if p is None else f"{p:.0%}"
    print(f"{r.name:<12} 預估 {r.expected_placement:.1f} 名 | 到得了 {pct(r.p_reach)}（一般 {pct(r.p_reach_ref)}）"
          f" 到位後 {r.strength:.1f} 名 撐得到 {pct(r.p_survive)} | 契合：裝備 {r.s_item:.0f} 海克斯 {r.s_augment:.0f}")
    for note in (reach_note(r), survive_note(r)):
        if note:
            print(f"    {note}")
    for s in r.slammable_now:
        print(f"    可立即合成：{s['item_name']} → {s['unit']}")
    print("    缺件：", {db.name_of(k): v for k, v in r.missing_components.items()})
    for label, recs in (("徽章", r.emblem_recs), ("神器", r.artifact_recs)):
        if recs:
            print(f"    {label}：" + "、".join(f"{x['item_name']}→{x['unit']}（{STATUS_ZH[x['status']]}）" for x in recs))
print("\n--- LLM context ---")
print(json.dumps(to_llm_context(db, state, results, top_n=1), ensure_ascii=False, indent=2))
