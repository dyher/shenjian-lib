#!/usr/bin/env python3
"""神劍內容資料生成：萃取資料 -> shenjian-lib/data/content.json（可重跑、deterministic）。

來源（唯讀，不改原件）：
  ../../data/npcs.json          對話 9,578 段
  ../../data/items.json         物品（取 block0 有名 2,074；四塊相同，見 data/欄位說明.md）
  ../../data/skills.json        技能 146（slots=Skill.dat header byte3【推斷】）
  ../../data/monster_cache.json 每圖怪物 id 清單 75 圖 403 項【推斷語意】
  ../../client_extracted/神劍/Map/MapXX.blk  地圖格（8B 檔頭 w,h i32 + w*h byte）

推斷標記（誠實保留，勿當原版事實）：
  - 對話分類：關鍵字推斷，cat=優先序首個命中，tags=全部命中；無命中=一般。
  - 怪物座標【推斷座標，blk真格】：座標本身是生成的，但保證落在 blk 值=1 的格上
    （值1=可行走【推斷】，源自 AO 對照；神劍格值 3/4 語意未定，不使用。
    例外：酒館37/城主大廳60 兩張室內圖無值1格（僅0/2/3），fallback 值2【推斷室內可行走】，
    該圖 blk.walkable_value=2 標明，其餘圖皆為 1）。
    索引假設 row-major：cell = grid[y*w+x]【推斷，未對照 exe】。
  - 怪物 hp/exp/atk/level_est：公式推斷（見 monster_stats），def_id 順序不假設強弱
    （新手圖楊柳野店即有 200+ 的 id），同 def_id 跨圖數值一致。
  - 商店分類依物品名關鍵字推斷；價格公式推斷（類別基價 x 稀有度 x 類內 id 序位），
    稀有度取自物品說明「稀有度:N」【實測文字】，無標示者以 2 計。
輸出單檔 compact JSON（<3MB），無時間戳，同輸入必同輸出。
"""
import argparse
import hashlib
import json
import math
import re
import struct
import sys
from collections import Counter
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent          # shenjian-lib/
ROOT = LIB.parent                                       # projects/shenjian/

# ---------------------------------------------------------------- 對話分類
# 優先序即 cat 判定序：傳送 > 商店 > 轉職 > 陣營 > 任務 > 一般（關鍵字推斷）
DIALOGUE_KEYWORDS = [
    ("傳送", ["傳送", "送我至", "送我到", "送我去"]),
    ("商店", ["商店", "購買", "販賣", "買賣", "價格", "多少錢", "要買",
              "買下", "賣給", "收購", "商品", "貨品", "官銀"]),
    ("轉職", ["轉職", "就職", "職業", "拜師", "入門", "轉生"]),
    ("陣營", ["陣營", "善良方", "惡人方", "中立方", "俠客", "強盜", "國戰"]),
    ("任務", ["任務", "委託", "收集", "消滅", "討伐", "尋找", "交給我", "證明"]),
]


def classify_dialogue(text):
    tags = [cat for cat, kws in DIALOGUE_KEYWORDS if any(k in text for k in kws)]
    return (tags[0] if tags else "一般"), tags


# ---------------------------------------------------------------- 物品分類/價格
# 依物品名關鍵字推斷；順序即優先序（書冊類先排除，避免「劍法秘笈」進武器店）
ITEM_EXCLUDE_MISC = ["書", "冊", "頁", "秘笈", "染料", "令牌", "勳章", "銀票", "地圖", "鑰匙", "譜"]
ITEM_KEYWORDS = [
    ("武器", ["劍", "刀", "槍", "弓", "杖", "鞭", "戟", "斧", "錘", "棍", "棒",
              "扇", "爪", "刃", "鏢", "弩", "炮", "銃", "暗器", "箭", "武具", "匕首"]),
    ("防具", ["甲", "鎧", "衣", "袍", "帽", "盔", "靴", "鞋", "護腕", "護手",
              "盾", "褲", "裙", "衫", "褂", "斗笠", "面具", "耳環", "項鍊",
              "戒指", "手套", "腰帶", "披風", "護肩", "護腿", "頭巾", "簪", "冠", "兜", "服"]),
    ("藥品", ["藥", "丹", "丸", "膏", "仙草", "靈芝", "人參", "雪蓮", "青靈草",
              "赤靈花", "翠靈葉", "銀靈果", "金靈菇", "熊膽", "虎膽", "麒麟膽",
              "解毒", "金創", "補血", "補氣", "回復", "恢復劑"]),
    ("食物", ["肉", "酒", "飯", "麵", "湯", "茶", "果", "蛋", "魚", "蝦", "蟹",
              "貝", "菜", "米", "餅", "糕", "糖", "鹽", "辣椒", "香菇", "蓮子",
              "瓜", "豆", "桃", "梨", "包子", "饅頭", "餃", "食", "拼盤", "料理",
              "烤", "炒", "燉"]),
]
ITEM_BASE_PRICE = {"武器": 250, "防具": 140, "藥品": 60, "食物": 12, "雜貨": 40}
RARITY_RE = re.compile(r"稀有度[:：]\s*(\d+)")


def classify_item(name):
    if any(k in name for k in ITEM_EXCLUDE_MISC):
        return "雜貨"
    for cat, kws in ITEM_KEYWORDS:
        if any(k in name for k in kws):
            return cat
    return "雜貨"


def item_price(cat, rarity, rank_frac):
    """價格推斷：基價 x (1+0.8*(稀有度-1)) x (1+2*類內序位)，四捨五入到 5 兩，下限 5。"""
    r = rarity if rarity is not None else 2
    raw = ITEM_BASE_PRICE[cat] * (1 + 0.8 * (r - 1)) * (1 + 2 * rank_frac)
    return max(5, int(round(raw / 5.0)) * 5)


# ---------------------------------------------------------------- 怪物
def monster_stats(def_id):
    """數值推斷公式：level_est 為 def_id 的 deterministic 偽等級（5..50），
    不假設 id 順序代表強弱；hp=30+18*lv+(def_id%7)*10，exp=10+8*lv，atk=3+lv//2。"""
    lv = 5 + (def_id * 37) % 46
    return {"level_est": lv, "hp": 30 + 18 * lv + (def_id % 7) * 10,
            "exp": 10 + 8 * lv, "atk": 3 + lv // 2}


def _hash_int(*parts):
    return int(hashlib.md5(":".join(str(p) for p in parts).encode()).hexdigest()[:8], 16)


def load_blk(path):
    b = path.read_bytes()
    w, h = struct.unpack("<ii", b[:8])
    grid = b[8:]
    assert len(grid) == w * h, f"{path}: blk 長度 {len(grid)} != {w}*{h}"
    return w, h, grid


def scatter_spawns(map_id, entries, w, h, grid):
    """每圖生成數 = min(64, max(12, 條目數*4))，def_id 依 cache 條目順序 round-robin
    （重複條目自然權重較高）；地圖切 sector 逐格散佈，sector 內以 hash 選 blk 值=1 的格，
    碰撞時在 sector 清單內 deterministic 探測下一格。座標【推斷】，格值為真。"""
    target = min(64, max(12, len(entries) * 4))
    walk_value = 1 if 1 in grid else 2  # 室內圖 37/60 無值1，fallback 值2【推斷】
    walkable = [(i % w, i // w) for i, v in enumerate(grid) if v == walk_value]
    assert walkable, f"map{map_id}: 無 blk 值={walk_value} 的格"
    cols = max(1, math.ceil(math.sqrt(target * w / h)))
    rows = max(1, math.ceil(target / cols))
    sectors = {}
    for x, y in walkable:
        sectors.setdefault((min(cols - 1, x * cols // w),
                            min(rows - 1, y * rows // h)), []).append((x, y))
    used, spawns = set(), []
    for i in range(target):
        def_id = entries[i % len(entries)]
        occ = i // len(entries)
        cells = sectors.get((i % cols, (i // cols) % rows)) or walkable
        start = _hash_int("sj-spawn", map_id, def_id, occ, i) % len(cells)
        for step in range(len(cells)):
            x, y = cells[(start + step) % len(cells)]
            if (x, y) not in used:
                break
        else:  # sector 全滿，退回全圖探測
            start = _hash_int("sj-spawn-fb", map_id, i) % len(walkable)
            for step in range(len(walkable)):
                x, y = walkable[(start + step) % len(walkable)]
                if (x, y) not in used:
                    break
        used.add((x, y))
        spawns.append({"def_id": def_id, "x": x, "y": y, **monster_stats(def_id)})
    return spawns, len(walkable), walk_value


# ---------------------------------------------------------------- 主流程
def build(data_dir, blk_dir):
    npcs = json.loads((data_dir / "npcs.json").read_text(encoding="utf-8"))
    items_src = json.loads((data_dir / "items.json").read_text(encoding="utf-8"))["records"]
    skills_src = json.loads((data_dir / "skills.json").read_text(encoding="utf-8"))["records"]
    cache = json.loads((data_dir / "monster_cache.json").read_text(encoding="utf-8"))["records"]

    # 1) dialogues 全量：id -> {cat, tags, text}
    dialogues, dialogue_index = {}, {}
    for d in npcs["dialogues"]:
        cat, tags = classify_dialogue(d["text"])
        dialogues[str(d["id"])] = {"cat": cat, "tags": tags, "text": d["text"]}
        dialogue_index.setdefault(cat, []).append(d["id"])
    for cat in ["傳送", "商店", "轉職", "陣營", "任務", "一般"]:
        dialogue_index.setdefault(cat, [])

    # 4) items 全表摘要（block0 有名）+ 分類/稀有度/價格
    raw_items = [r for r in items_src if r["block"] == 0 and r["defined"]]
    raw_items.sort(key=lambda r: r["id"])
    cat_totals = Counter(classify_item(r["name"]) for r in raw_items)
    cat_seen = Counter()
    items = []
    for r in raw_items:
        cat = classify_item(r["name"])
        m = RARITY_RE.search(r["desc"] or "")
        rarity = int(m.group(1)) if m else None
        rank_frac = cat_seen[cat] / max(1, cat_totals[cat] - 1)
        cat_seen[cat] += 1
        items.append({"id": r["id"], "name": r["name"], "desc": r["desc"],
                      "cat": cat, "rarity": rarity,
                      "price": item_price(cat, rarity, rank_frac)})

    # 4) skills 全表摘要（slots=header byte3【推斷】）
    skills = [{"id": r["id"], "name": r["name"], "desc": r["desc"],
               "slots": r["header_u8"][3],
               "passive": 1 if "[被動技能]" in (r["desc"] or "") else 0}
              for r in skills_src if r["defined"]]
    skills.sort(key=lambda r: r["id"])

    # 3) shops：每件物品恰入一店；武器/防具稀有度>=9 入高級店
    shop_defs = [("weapon", "武器店", "武器"), ("weapon_hi", "高級武器店", "武器"),
                 ("armor", "防具店", "防具"), ("armor_hi", "高級防具店", "防具"),
                 ("medicine", "藥品店", "藥品"), ("food", "食物店", "食物"),
                 ("misc", "雜貨店", "雜貨")]
    shops = {sid: {"shop_id": sid, "name": name, "cat": cat, "items": []}
             for sid, name, cat in shop_defs}
    for it in items:
        hi = it["rarity"] is not None and it["rarity"] >= 9
        sid = {"武器": "weapon_hi" if hi else "weapon",
               "防具": "armor_hi" if hi else "armor",
               "藥品": "medicine", "食物": "food", "雜貨": "misc"}[it["cat"]]
        shops[sid]["items"].append({"item_id": it["id"], "name": it["name"],
                                    "price": it["price"]})
    shops = [shops[sid] for sid, _, _ in shop_defs]

    # 2) monster_dist：75 圖全列（空圖 spawns=[]），有條目者散佈生成
    monster_dist, skipped = [], []
    for rec in cache:
        mid, entries = rec["map_id"], rec["monster_ids"]
        entry = {"map_id": mid, "map_name": rec["map_name"],
                 "cache_entries": entries, "spawns": []}
        if entries:
            blk_path = blk_dir / f"Map{mid:02d}.blk"
            if not blk_path.exists():
                skipped.append(mid)
            else:
                w, h, grid = load_blk(blk_path)
                spawns, n_walk, walk_value = scatter_spawns(mid, entries, w, h, grid)
                entry["blk"] = {"width": w, "height": h, "walkable_value": walk_value,
                                "walkable_cells": n_walk}
                entry["spawns"] = spawns
        monster_dist.append(entry)

    counts = {
        "dialogues": len(dialogues),
        "dialogue_by_cat": {c: len(dialogue_index[c]) for c in dialogue_index},
        "items": len(items),
        "items_by_cat": dict(cat_totals),
        "skills": len(skills),
        "shops": len(shops),
        "shop_items": sum(len(s["items"]) for s in shops),
        "monster_maps": len(monster_dist),
        "monster_maps_nonempty": sum(1 for e in monster_dist if e["spawns"]),
        "monster_cache_entries": sum(len(e["cache_entries"]) for e in monster_dist),
        "monster_spawns": sum(len(e["spawns"]) for e in monster_dist),
        "monster_maps_skipped_no_blk": skipped,
    }
    return {
        "meta": {
            "generated_by": "tools/build_content.py（可重跑，deterministic，無時間戳）",
            "sources": ["../../data/npcs.json", "../../data/items.json（block0）",
                        "../../data/skills.json", "../../data/monster_cache.json",
                        "../../client_extracted/神劍/Map/MapXX.blk"],
            "inference_notes": {
                "dialogue_cat": "關鍵字推斷，優先序 傳送>商店>轉職>陣營>任務>一般；tags 為全部命中類別",
                "dialogue_keywords": {c: kws for c, kws in DIALOGUE_KEYWORDS},
                "monster_coord": "【推斷座標，blk真格】座標生成但保證落在 blk 值=1 的格（值1=可行走【推斷】源自AO對照，3/4語意未定不使用）；索引 row-major grid[y*w+x]【推斷】；每圖生成 min(64,max(12,條目*4)) 隻，def_id 依 cache 條目 round-robin，sector 散佈+hash 選格；室內圖37/60無值1格 fallback 值2（blk.walkable_value 標明）",
                "monster_stats": "【推斷公式】level_est=5+(def_id*37)%46；hp=30+18*lv+(def_id%7)*10；exp=10+8*lv；atk=3+lv//2。def_id 順序不假設強弱，同 def 跨圖一致",
                "item_cat": "依物品名關鍵字推斷（書冊/染料/令牌等先歸雜貨；武器>防具>藥品>食物>雜貨）",
                "item_price": "【推斷公式】類別基價（武器250/防具140/藥品60/食物12/雜貨40）x(1+0.8*(稀有度-1))x(1+2*類內id序位)，四捨五入至5兩，下限5；稀有度取自說明「稀有度:N」，無標示以2計",
                "shop_assign": "每件物品恰入一店；武器/防具稀有度>=9 入高級店",
                "skill_slots": "Skill.dat header byte3【推斷技能格需求】；passive 依說明 [被動技能] 標記",
            },
            "counts": counts,
        },
        "dialogues": dialogues,
        "dialogue_index": dialogue_index,
        "monster_dist": monster_dist,
        "shops": shops,
        "items": items,
        "skills": skills,
    }


def validate(content, blk_dir):
    """獨立驗證：筆數、商店覆蓋、座標皆在 blk 值=1 格且同圖不重複。"""
    c = content["meta"]["counts"]
    assert c["dialogues"] == 9578 == len(content["dialogues"])
    assert sum(c["dialogue_by_cat"].values()) == 9578
    assert c["items"] == 2074 == len(content["items"])
    assert c["skills"] == 146 == len(content["skills"])
    shop_ids = [i["item_id"] for s in content["shops"] for i in s["items"]]
    assert sorted(shop_ids) == sorted(i["id"] for i in content["items"]), "商店未恰覆蓋全部物品"
    assert c["monster_cache_entries"] == 403
    for e in content["monster_dist"]:
        if not e["spawns"]:
            continue
        assert len(e["spawns"]) <= 64
        assert set(s["def_id"] for s in e["spawns"]) <= set(e["cache_entries"])
        w, h, grid = load_blk(blk_dir / f"Map{e['map_id']:02d}.blk")
        pts = [(s["x"], s["y"]) for s in e["spawns"]]
        assert len(set(pts)) == len(pts), f"map{e['map_id']} 座標重複"
        for x, y in pts:
            assert 0 <= x < w and 0 <= y < h and grid[y * w + x] == e["blk"]["walkable_value"], \
                f"map{e['map_id']} ({x},{y}) 非 blk walkable_value 格"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data")
    ap.add_argument("--blk-dir", type=Path, default=ROOT / "client_extracted" / "神劍" / "Map")
    ap.add_argument("--out", type=Path, default=LIB / "data" / "content.json")
    args = ap.parse_args()

    content = build(args.data_dir, args.blk_dir)
    validate(content, args.blk_dir)
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":")) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    # 寫後重載驗證 JSON 可載入且筆數一致
    reloaded = json.loads(args.out.read_text(encoding="utf-8"))
    assert reloaded["meta"]["counts"] == content["meta"]["counts"]
    size = args.out.stat().st_size
    assert size < 3 * 1024 * 1024, f"content.json {size} bytes >= 3MB"
    print(json.dumps(content["meta"]["counts"], ensure_ascii=False, indent=1))
    print(f"out={args.out} bytes={size} ({size/1024:.0f} KiB) shops=" +
          ",".join(f"{s['name']}:{len(s['items'])}" for s in content["shops"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
