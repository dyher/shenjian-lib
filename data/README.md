# data
seed.json 種子（地圖名/物品/技能樣本來自 client 萃取，
NPC/怪物座標推斷）；shenjian.db 執行時產生，不入版控。
content.json 內容全量（對話 9,578 分類、怪物分佈 67 圖
1,636 隻【推斷座標，blk真格】、7 商店覆蓋物品 2,074、
物品/技能 146 全表），由 `../tools/build_content.py`
自 `../../data/` 萃取資料 deterministic 生成，可重跑；
推斷公式與誠實保留見 content.json 的 meta.inference_notes。
