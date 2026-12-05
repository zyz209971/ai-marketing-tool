"""Create an isolated RAG runtime containing only the five evaluation products."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

PRODUCTS = [
    {
        "record_type": "product",
        "product_id": "eval-01",
        "brand": "瑞幸咖啡经营演示",
        "product_name": "生椰拿铁",
        "price": "20元",
        "selling_points": "浓缩咖啡融入椰浆，微甜顺滑",
        "category": "拿铁",
    },
    {
        "record_type": "product",
        "brand": "瑞幸咖啡经营演示",
        "product_id": "eval-02",
        "product_name": "鲜萃轻轻茉莉",
        "price": "18元",
        "selling_points": "茉莉花茶搭配乳基底，花香清爽",
        "category": "轻乳茶",
    },
    {
        "record_type": "product",
        "brand": "瑞幸咖啡经营演示",
        "product_id": "eval-03",
        "product_name": "抹茶奶酪拿铁",
        "price": "23元",
        "selling_points": "抹茶搭配牛奶与奶酪，口感醇厚",
        "category": "非咖啡饮品",
    },
    {
        "record_type": "product",
        "brand": "瑞幸咖啡经营演示",
        "product_id": "eval-04",
        "product_name": "标准美式",
        "price": "16元",
        "selling_points": "浓缩咖啡加水，带坚果香调",
        "category": "美式",
    },
    {
        "record_type": "product",
        "brand": "瑞幸咖啡经营演示",
        "product_id": "eval-05",
        "product_name": "生椰杨枝甘露",
        "price": "21元",
        "selling_points": "芒果、西柚搭配椰浆，果香与椰香交融",
        "category": "非咖啡饮品",
    },
]


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("用法: python evaluation/seed_runtime.py <runtime-dir>")
    runtime = Path(sys.argv[1]).resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    os.environ["APP_DATA_DIR"] = str(runtime)
    os.environ["BRAND_DATABASE_URL"] = "sqlite:///" + (runtime / "brand-knowledge.db").as_posix()
    os.environ["BRAND_STORAGE_DIR"] = str(runtime / "brand-files")
    os.environ["WORKSPACE_LOCAL_ONLY"] = "true"
    os.environ["SEED_DEMO_DATA"] = "false"
    # Do not let the evaluation text key turn product seeding into network-heavy
    # embedding calls; the task runner uses lexical retrieval.
    os.environ["EMBED_API_KEY"] = ""
    os.environ["EMBED_MODEL"] = ""

    from app import knowledge, rag

    stats = rag.ingest_records(PRODUCTS, append=False)

    # A real brand/catalog gives the agent a deterministic SKU fallback and a
    # confirmed product context, even when RAG is unavailable at runtime.
    brand_id = "eval-brand"
    product_ids = {}
    with knowledge.engine.begin() as conn:
        from sqlalchemy import text
        conn.execute(text(
            "INSERT INTO kb_brands(id,owner_id,name,description,positioning,style,preference) "
            "VALUES(:id,:owner,:name,:intro,:position,:style,:preference) "
            "ON CONFLICT(id) DO UPDATE SET name=:name,description=:intro"
        ), {
            "id": brand_id,
            "owner": knowledge.SHARED_WORKSPACE,
            "name": "瑞幸咖啡经营演示",
            "intro": "评测用已确认品牌资料：五款饮品的名称、价格、分类与卖点均以产品知识库为准。",
            "position": "",
            "style": "",
            "preference": "",
        })
        for index, item in enumerate(PRODUCTS, 1):
            product_id = f"eval-{index:02d}"
            product_ids[item["product_name"]] = product_id
            conn.execute(text(
                "INSERT INTO kb_products(id,brand_id,name,spec,price_confirmed_at,price,selling,"
                "image_document_id,category,archived,updated) "
                "VALUES(:id,:brand,:name,'', '',:price,:selling,'',:category,0,0) "
                "ON CONFLICT(id) DO UPDATE SET name=:name,price=:price,selling=:selling,category=:category,archived=0"
            ), {
                "id": product_id,
                "brand": brand_id,
                "name": item["product_name"],
                "price": item["price"],
                "selling": item["selling_points"],
                "category": item["category"],
            })
    print(json.dumps({
        "runtime": str(runtime),
        "stats": stats,
        "brand_id": brand_id,
        "product_ids": product_ids,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
